"use client";

/**
 * Canonical consumer session/navigation adapter for the CopilotKit chat.
 *
 * SessionProvider remains the sole owner of persisted conversation identities.
 * This adapter performs no history writes, provider routing, or SDK inference.
 * It is mounted by the dashboard on the draft cutover branch; browser and
 * release parity remain unverified until acceptance runs against that revision.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { FileText, Loader2, MoreHorizontal, Plus, Search } from "lucide-react";

import { useSession, type Session } from "@/components/chat/SessionProvider";
import { apiClient, captureApiPrincipalScope, isCurrentApiPrincipalScope, type ApiPrincipalScope } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import { KarenCopilotChat } from "./KarenCopilotChat";
import { KarenComposerRuntimeCatalog } from "../KarenComposerRuntimeCatalog";
import type { ComposerModelRequest } from "../KarenComposerRuntimeCatalog";

type SearchHit = {
  conversation_id: string;
  title: string;
  updated_at: string;
  match_kind: "title" | "message";
  excerpt: string;
  message_id: string | null;
};
type SearchPage = { hits: SearchHit[]; has_more: boolean };
type SearchMode = "exact" | "hybrid";
type DateFilterRange = "all" | "7d" | "30d";
type HybridSearchHit = {
  conversation_id: string;
  title: string;
  updated_at: string;
  is_active: boolean;
  match_kind: "title" | "message" | "summary" | "fts" | "semantic";
  match_signals: string[];
  relevance_score: number;
  excerpt: string;
  message_id: string | null;
};
type HybridSearchPage = {
  hits: HybridSearchHit[];
  has_more: boolean;
  retrieval_mode: string;
  semantic_status: string;
};
type ConversationRecallBrief = {
  schema_version: string;
  conversation_id: string;
  title: string;
  status: "empty" | "ready" | string;
  read_only: boolean;
  execution_notice: string;
  preview: string | null;
  last_verified_objective: { text: string; actor: string; source_message_id: string } | null;
  subjects: string[];
  user_decisions: Array<{ text: string; actor: string; source_message_id: string }>;
  verified_outcomes: Array<{
    kind: string;
    summary: string;
    verified: boolean;
    source_message_id: string;
    task_id?: string | null;
    cron_id?: string | null;
    timezone_id?: string | null;
    agent?: string | null;
    source_count?: number | null;
  }>;
  assistant_recommendations: Array<{
    text: string;
    actor: string;
    executed?: boolean | null;
    source_message_id: string;
  }>;
  outstanding_work: Array<{
    kind: string;
    summary: string;
    slot?: string | null;
    missing_fields: string[];
    source_message_id?: string | null;
  }>;
  blockers: Array<{
    kind: string;
    reason: string;
    summary: string;
    source_message_id: string;
  }>;
  unsent_draft: { present: boolean; char_count: number; attachment_count: number };
  source_message_ids: string[];
  summary_revision: {
    message_count: number;
    last_message_id: string | null;
    transcript_digest: string;
    is_current: boolean;
    stored_at: string | null;
  };
};
const SEARCH_LIMIT = 20;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const CURSOR_DATE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?$/;

// Preserve PostgreSQL's microsecond cursor precision without Date truncation.
function searchOrderKey(hit: SearchHit): string {
  const [seconds, fraction = ""] = hit.updated_at.split(".");
  return seconds + "." + fraction.padEnd(6, "0") + ":" + hit.conversation_id.toLowerCase();
}

function readSearchPage(value: unknown, before?: SearchHit): SearchPage {
  if (!value || typeof value !== "object") throw new Error("Invalid search response");
  const page = value as Partial<SearchPage>;
  if (!Array.isArray(page.hits) || page.hits.length > SEARCH_LIMIT ||
      typeof page.has_more !== "boolean" || (page.has_more && page.hits.length !== SEARCH_LIMIT)) {
    throw new Error("Invalid search response");
  }
  const seen = new Set<string>();
  const hits = page.hits.map(hit => {
    if (!hit || typeof hit !== "object" || typeof hit.conversation_id !== "string" ||
        !UUID.test(hit.conversation_id) || seen.has(hit.conversation_id.toLowerCase()) ||
        typeof hit.title !== "string" || Array.from(hit.title).length > 240 ||
        typeof hit.excerpt !== "string" || Array.from(hit.excerpt).length > 240 ||
        typeof hit.updated_at !== "string" || !CURSOR_DATE.test(hit.updated_at) ||
        !Number.isFinite(Date.parse(hit.updated_at + "Z")) ||
        (hit.match_kind !== "title" && hit.match_kind !== "message") ||
        (hit.match_kind === "title" ? hit.message_id !== null :
          typeof hit.message_id !== "string" || !UUID.test(hit.message_id))) {
      throw new Error("Invalid search result");
    }
    seen.add(hit.conversation_id.toLowerCase());
    return {
      conversation_id: hit.conversation_id, title: hit.title,
      updated_at: hit.updated_at, match_kind: hit.match_kind,
      excerpt: hit.excerpt, message_id: hit.message_id,
    };
  });
  let previous = before ? searchOrderKey(before) : null;
  for (const hit of hits) {
    const key = searchOrderKey(hit);
    if (previous !== null && key >= previous) throw new Error("Invalid search result order");
    previous = key;
  }
  return { hits, has_more: page.has_more };
}

function readHybridSearchPage(value: unknown): HybridSearchPage {
  if (!value || typeof value !== "object") throw new Error("Invalid hybrid search response");
  const page = value as Partial<HybridSearchPage>;
  if (
    !Array.isArray(page.hits) ||
    page.hits.length > SEARCH_LIMIT ||
    typeof page.has_more !== "boolean" ||
    (page.has_more && page.hits.length !== SEARCH_LIMIT) ||
    typeof page.retrieval_mode !== "string" ||
    typeof page.semantic_status !== "string"
  ) {
    throw new Error("Invalid hybrid search response");
  }
  const seen = new Set<string>();
  const validKinds = new Set(["title", "message", "summary", "fts", "semantic"]);
  const hits: HybridSearchHit[] = page.hits.map(hit => {
    if (
      !hit ||
      typeof hit !== "object" ||
      typeof hit.conversation_id !== "string" ||
      !UUID.test(hit.conversation_id) ||
      seen.has(hit.conversation_id.toLowerCase()) ||
      typeof hit.title !== "string" ||
      Array.from(hit.title).length > 240 ||
      typeof hit.excerpt !== "string" ||
      Array.from(hit.excerpt).length > 240 ||
      typeof hit.updated_at !== "string" ||
      !CURSOR_DATE.test(hit.updated_at) ||
      !Number.isFinite(Date.parse(hit.updated_at + "Z")) ||
      typeof hit.is_active !== "boolean" ||
      !validKinds.has(String(hit.match_kind)) ||
      !Array.isArray(hit.match_signals) ||
      typeof hit.relevance_score !== "number" ||
      !Number.isFinite(hit.relevance_score) ||
      (hit.message_id !== null && (typeof hit.message_id !== "string" || !UUID.test(hit.message_id)))
    ) {
      throw new Error("Invalid hybrid search result");
    }
    seen.add(hit.conversation_id.toLowerCase());
    return {
      conversation_id: hit.conversation_id,
      title: hit.title,
      updated_at: hit.updated_at,
      is_active: hit.is_active,
      match_kind: hit.match_kind,
      match_signals: hit.match_signals.filter((s): s is string => typeof s === "string"),
      relevance_score: hit.relevance_score,
      excerpt: hit.excerpt,
      message_id: hit.message_id,
    };
  });
  return {
    hits,
    has_more: page.has_more,
    retrieval_mode: page.retrieval_mode,
    semantic_status: page.semantic_status,
  };
}

function formatHybridSignals(hit: HybridSearchHit): string {
  const labels = hit.match_signals.map(sig => {
    if (sig === "title_exact") return "Title exact";
    if (sig === "summary_exact") return "Summary exact";
    if (sig === "message_exact") return "Message exact";
    if (sig === "full_text") return "Full-text";
    if (sig === "semantic") return "Semantic";
    return sig;
  });
  const base = labels.length > 0 ? labels.join(" + ") : "Match";
  return hit.is_active ? base : `${base} · Archived`;
}

type DateGroupLabel = "Today" | "Yesterday" | "Previous 7 days" | "Older";

function getDateGroupLabel(date: Date, now: Date): DateGroupLabel {
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startOfDate = new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const diffDays = Math.floor((startOfToday - startOfDate) / (24 * 60 * 60 * 1000));
  if (diffDays <= 0) return "Today";
  if (diffDays === 1) return "Yesterday";
  if (diffDays <= 7) return "Previous 7 days";
  return "Older";
}

function groupSessionsByDate(sessions: Session[]): Array<{ label: DateGroupLabel; items: Session[] }> | null {
  const hasAnyValidDate = sessions.some(
    session => session.updatedAt instanceof Date && !Number.isNaN(session.updatedAt.getTime()),
  );
  if (!hasAnyValidDate || sessions.length === 0) {
    return null;
  }
  const now = new Date();
  const order: DateGroupLabel[] = ["Today", "Yesterday", "Previous 7 days", "Older"];
  const buckets = new Map<DateGroupLabel, Session[]>();
  for (const label of order) buckets.set(label, []);
  for (const session of sessions) {
    const validDate =
      session.updatedAt instanceof Date && !Number.isNaN(session.updatedAt.getTime());
    const label: DateGroupLabel = validDate ? getDateGroupLabel(session.updatedAt, now) : "Older";
    buckets.get(label)!.push(session);
  }
  return order
    .map(label => ({ label, items: buckets.get(label)! }))
    .filter(group => group.items.length > 0);
}

/** Both consumer history surfaces share one transient, principal-fenced search. */
function ConversationDiscovery({
  sessions, currentId, disabled, inputId, label, groupLabel, inputRef, onOpen,
  hasMoreSessions = false, totalSessionCount, isLoadingMoreSessions = false,
  sessionsListError = null, onLoadMore, onRetryList,
}: {
  sessions: Session[];
  currentId?: string;
  disabled: boolean;
  inputId: string;
  label: string;
  groupLabel: string;
  inputRef?: RefObject<HTMLInputElement>;
  onOpen: (id: string) => void;
  hasMoreSessions?: boolean;
  totalSessionCount?: number;
  isLoadingMoreSessions?: boolean;
  sessionsListError?: string | null;
  onLoadMore?: () => Promise<boolean> | void;
  onRetryList?: () => Promise<boolean> | void;
}) {
  const { user, isAuthenticated } = useAuth();
  const [query, setQuery] = useState("");
  const [searchMode, setSearchMode] = useState<SearchMode>("exact");
  const [dateRange, setDateRange] = useState<DateFilterRange>("all");
  const [includeArchived, setIncludeArchived] = useState(false);
  const [result, setResult] = useState<{ scope: ApiPrincipalScope; page: SearchPage } | null>(null);
  const [hybridResult, setHybridResult] = useState<{ scope: ApiPrincipalScope; page: HybridSearchPage } | null>(null);
  const [error, setError] = useState(false);
  const [loading, setLoading] = useState(false);
  const pending = useRef<AbortController | null>(null);
  const live = useRef(false);

  const invalidate = () => {
    pending.current?.abort();
    pending.current = null;
  };
  useLayoutEffect(() => {
    live.current = true;
    setQuery("");
    setSearchMode("exact");
    setDateRange("all");
    setIncludeArchived(false);
    setResult(null);
    setHybridResult(null);
    setLoading(false);
    setError(false);
    return () => { live.current = false; invalidate(); };
  }, [user?.tenant_id, user?.user_id, isAuthenticated]);

  const principalAvailable = !!(isAuthenticated && user &&
    captureApiPrincipalScope(user.tenant_id, user.user_id));
  const needle = query.trim();
  const page = result && isAuthenticated && user?.tenant_id === result.scope.tenant_id &&
    user?.user_id === result.scope.user_id && isCurrentApiPrincipalScope(result.scope)
    ? result.page : null;
  const hybridPage = hybridResult && isAuthenticated && user?.tenant_id === hybridResult.scope.tenant_id &&
    user?.user_id === hybridResult.scope.user_id && isCurrentApiPrincipalScope(hybridResult.scope)
    ? hybridResult.page : null;

  const search = async (cursor?: SearchHit, hybridCursor?: HybridSearchHit) => {
    if (disabled || pending.current || !needle || !isAuthenticated || !user) return;
    const scope = captureApiPrincipalScope(user.tenant_id, user.user_id);
    setResult(null);
    setHybridResult(null);
    setError(false);
    if (!scope) { setError(true); return; }
    const controller = new AbortController();
    pending.current = controller;
    setLoading(true);
    const current = () => live.current && pending.current === controller &&
      !controller.signal.aborted && isCurrentApiPrincipalScope(scope);
    try {
      if (searchMode === "hybrid") {
        let updatedAfter: string | undefined;
        if (dateRange === "7d") {
          updatedAfter = new Date(Date.now() - 7 * 24 * 60 * 60 * 1000).toISOString();
        } else if (dateRange === "30d") {
          updatedAfter = new Date(Date.now() - 30 * 24 * 60 * 60 * 1000).toISOString();
        }
        const response = await apiClient.post<unknown>("/api/conversations/search/hybrid", {
          text: needle,
          limit: SEARCH_LIMIT,
          include_archived: includeArchived,
          include_semantic: true,
          sort: "relevance",
          ...(updatedAfter ? { updated_after: updatedAfter } : {}),
          ...(hybridCursor ? {
            before_score: hybridCursor.relevance_score,
            before_updated_at: hybridCursor.updated_at,
            before_conversation_id: hybridCursor.conversation_id,
          } : {}),
        }, { signal: controller.signal }, scope);
        if (!current()) return;
        const next = readHybridSearchPage(response);
        if (hybridCursor && next.hits.some(hit => hit.conversation_id.toLowerCase() === hybridCursor.conversation_id.toLowerCase())) {
          throw new Error("Repeated hybrid search cursor identity");
        }
        setHybridResult({ scope, page: next });
      } else {
        const response = await apiClient.post<unknown>("/api/conversations/search", {
          text: needle, limit: SEARCH_LIMIT,
          ...(cursor ? { before_updated_at: cursor.updated_at,
            before_conversation_id: cursor.conversation_id } : {}),
        }, { signal: controller.signal }, scope);
        if (!current()) return;
        const next = readSearchPage(response, cursor);
        if (cursor && next.hits.some(hit => hit.conversation_id.toLowerCase() === cursor.conversation_id.toLowerCase())) {
          throw new Error("Repeated search cursor identity");
        }
        setResult({ scope, page: next });
      }
    } catch {
      if (current()) setError(true);
    } finally {
      if (pending.current === controller) {
        pending.current = null;
        if (live.current) setLoading(false);
      }
    }
  };
  const openResult = (id: string) => {
    if (disabled || !isAuthenticated || !user) return;
    if (needle) {
      const hasValidExact = page && result && isCurrentApiPrincipalScope(result.scope);
      const hasValidHybrid = hybridPage && hybridResult && isCurrentApiPrincipalScope(hybridResult.scope);
      if (searchMode === "hybrid" ? !hasValidHybrid : !hasValidExact) return;
    }
    if (!needle && !captureApiPrincipalScope(user.tenant_id, user.user_id)) return;
    onOpen(id);
  };

  const renderSessionButton = (session: Session) => {
    const titleId = `${inputId}-${session.id}-title`;
    const previewText =
      typeof session.summary === "string" && session.summary.trim()
        ? session.summary.trim()
        : undefined;
    const previewId = previewText ? `${inputId}-${session.id}-preview` : undefined;
    const metaText = typeof session.messageCount === "number"
      ? `${session.messageCount} ${session.messageCount === 1 ? "message" : "messages"}`
      : undefined;
    const metaId = metaText ? `${inputId}-${session.id}-meta` : undefined;
    const describedBy = [previewId, metaId].filter(Boolean).join(" ") || undefined;
    return (
      <button key={session.id} type="button" disabled={disabled}
        data-conversation-id={session.id}
        aria-labelledby={titleId}
        aria-describedby={describedBy}
        aria-current={session.id === currentId ? "page" : undefined}
        onClick={() => openResult(session.id)}
        className="flex min-h-11 w-full items-start justify-between gap-2 rounded-lg px-3 py-2 text-left text-sm hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50 aria-[current=page]:bg-muted aria-[current=page]:font-semibold">
        <span className="min-w-0 flex-1">
          <span id={titleId} className="block truncate">
            {session.title || "Untitled conversation"}
          </span>
          {previewText && previewId && (
            <span id={previewId} className="block truncate text-xs font-normal text-muted-foreground">
              {previewText}
            </span>
          )}
        </span>
        {metaText && metaId && (
          <span id={metaId} className="shrink-0 pt-0.5 text-xs font-normal text-muted-foreground">
            {metaText}
          </span>
        )}
      </button>
    );
  };
  const dateGroups = !needle ? groupSessionsByDate(sessions) : null;
  const recentHeaderText =
    hasMoreSessions && typeof totalSessionCount === "number" && totalSessionCount > sessions.length
      ? `Showing ${sessions.length} of ${totalSessionCount} conversations`
      : sessions.length > 0
        ? `Recently loaded conversations (${sessions.length})`
        : "Recently loaded conversations";

  return (
    <div className="w-full space-y-2">
      <form onSubmit={event => { event.preventDefault(); void search(); }}>
        <label htmlFor={inputId} className="mb-2 block text-sm font-medium">{label}</label>
        <div className="flex gap-2">
          <input id={inputId} ref={inputRef} type="search" value={query} maxLength={160}
            onChange={event => {
              invalidate();
              setQuery(event.target.value);
              setResult(null); setHybridResult(null); setError(false); setLoading(false);
            }}
            aria-describedby={inputId + "-scope"}
            placeholder="Search conversations and messages"
            className="h-11 min-w-0 flex-1 rounded-xl border border-input bg-background px-3 text-base focus-visible:outline-2 focus-visible:outline-ring" />
          <button type="submit" disabled={disabled || loading || !needle || !principalAvailable}
            className="min-h-11 rounded-lg border border-input px-3 text-sm font-medium disabled:opacity-50">
            Search
          </button>
        </div>
        <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
          <div role="group" aria-label="Search mode" className="inline-flex rounded-lg border border-input p-0.5">
            <button type="button" aria-pressed={searchMode === "exact"}
              onClick={() => {
                invalidate();
                setSearchMode("exact");
                setResult(null); setHybridResult(null); setError(false); setLoading(false);
              }}
              className="rounded-md px-2 py-1 text-xs font-medium aria-pressed:bg-muted">
              Exact text
            </button>
            <button type="button" aria-pressed={searchMode === "hybrid"}
              onClick={() => {
                invalidate();
                setSearchMode("hybrid");
                setResult(null); setHybridResult(null); setError(false); setLoading(false);
              }}
              className="rounded-md px-2 py-1 text-xs font-medium aria-pressed:bg-muted">
              Smart hybrid
            </button>
          </div>
          {searchMode === "hybrid" && (
            <>
              <select aria-label="Date filter" value={dateRange}
                onChange={event => {
                  invalidate();
                  setDateRange(event.target.value as DateFilterRange);
                  setHybridResult(null); setError(false);
                }}
                className="h-8 rounded-md border border-input bg-background px-2 text-xs">
                <option value="all">Any time</option>
                <option value="7d">Past 7 days</option>
                <option value="30d">Past 30 days</option>
              </select>
              <label className="inline-flex cursor-pointer items-center gap-1.5 text-xs text-muted-foreground">
                <input type="checkbox" checked={includeArchived}
                  onChange={event => {
                    invalidate();
                    setIncludeArchived(event.target.checked);
                    setHybridResult(null); setError(false);
                  }} />
                Include archived
              </label>
            </>
          )}
        </div>
      </form>
      <p id={inputId + "-scope"} className="text-xs text-muted-foreground">
        Search eligible active conversations by title or exact message text. Private-persona and archived conversations are excluded.
      </p>
      <div role="group" aria-label={groupLabel} aria-busy={loading}
        className="max-h-64 overflow-y-auto">
        {!principalAvailable ? (
          <p role="status" className="py-3 text-sm text-muted-foreground">Verify your account before searching conversations.</p>
        ) : !needle ? (
          <>
            <p className="py-1 text-xs text-muted-foreground">{recentHeaderText}</p>
            {dateGroups ? (
              <div className="space-y-2">
                {dateGroups.map(group => (
                  <div key={group.label} role="group" aria-label={group.label}>
                    <p className="px-3 py-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
                      {group.label}
                    </p>
                    {group.items.map(renderSessionButton)}
                  </div>
                ))}
              </div>
            ) : (
              sessions.map(renderSessionButton)
            )}
          </>
        ) : loading ? (
          <p role="status" className="py-3 text-sm text-muted-foreground">Searching conversations…</p>
        ) : error ? (
          <p role="alert" className="py-3 text-sm text-muted-foreground">Conversation search is unavailable. Retry using Search.</p>
        ) : searchMode === "hybrid" && hybridPage ? (
          hybridPage.hits.length === 0 ? (
            <p role="status" className="py-3 text-sm text-muted-foreground">No matching eligible conversations.</p>
          ) : (
            <>
              <p role="status" className="py-1 text-xs text-muted-foreground">
                {hybridPage.semantic_status === "applied"
                  ? "Hybrid search: exact + full-text + semantic"
                  : hybridPage.semantic_status === "unavailable"
                    ? "Hybrid search: exact + full-text (semantic unavailable)"
                    : "Hybrid search: exact + full-text (no indexed semantic vectors yet)"}
              </p>
              {hybridPage.hits.map(hit => (
                <button key={hit.conversation_id} type="button" disabled={disabled}
                  data-conversation-id={hit.conversation_id}
                  aria-labelledby={inputId + "-" + hit.conversation_id + "-title " + inputId + "-" + hit.conversation_id + "-kind"}
                  aria-describedby={hit.excerpt && hit.excerpt !== hit.title ? inputId + "-" + hit.conversation_id + "-excerpt" : undefined}
                  aria-current={hit.conversation_id === currentId ? "page" : undefined}
                  onClick={() => openResult(hit.conversation_id)}
                  className="block min-h-11 w-full rounded-lg px-3 py-2 text-left text-sm hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50 aria-[current=page]:bg-muted">
                  <span id={inputId + "-" + hit.conversation_id + "-title"} className="block truncate font-medium">{hit.title || "Untitled conversation"}</span>
                  <span id={inputId + "-" + hit.conversation_id + "-kind"} className="block text-xs text-muted-foreground">{formatHybridSignals(hit)}</span>
                  {hit.excerpt && hit.excerpt !== hit.title && (
                    <span id={inputId + "-" + hit.conversation_id + "-excerpt"} className="block break-words whitespace-pre-wrap text-xs">{hit.excerpt}</span>
                  )}
                </button>
              ))}
            </>
          )
        ) : page ? (
          page.hits.length === 0 ? (
            <p role="status" className="py-3 text-sm text-muted-foreground">No matching eligible conversations.</p>
          ) : page.hits.map(hit => (
            <button key={hit.conversation_id} type="button" disabled={disabled}
              data-conversation-id={hit.conversation_id}
              aria-labelledby={inputId + "-" + hit.conversation_id + "-title " + inputId + "-" + hit.conversation_id + "-kind"}
              aria-describedby={hit.excerpt && hit.excerpt !== hit.title ? inputId + "-" + hit.conversation_id + "-excerpt" : undefined}
              aria-current={hit.conversation_id === currentId ? "page" : undefined}
              onClick={() => openResult(hit.conversation_id)}
              className="block min-h-11 w-full rounded-lg px-3 py-2 text-left text-sm hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50 aria-[current=page]:bg-muted">
              <span id={inputId + "-" + hit.conversation_id + "-title"} className="block truncate font-medium">{hit.title || "Untitled conversation"}</span>
              <span id={inputId + "-" + hit.conversation_id + "-kind"} className="block text-xs text-muted-foreground">{hit.match_kind === "title" ? "Title match" : "Message match"}</span>
              {hit.excerpt && hit.excerpt !== hit.title && (
                <span id={inputId + "-" + hit.conversation_id + "-excerpt"} className="block break-words whitespace-pre-wrap text-xs">{hit.excerpt}</span>
              )}
            </button>
          ))
        ) : (
          <p role="status" className="py-3 text-sm text-muted-foreground">Submit a search to find matching conversations.</p>
        )}
      </div>
      {!needle && sessionsListError && (
        <div role="alert" className="flex items-center justify-between gap-2 text-xs text-destructive">
          <span>{sessionsListError}</span>
          {onRetryList && (
            <button type="button" disabled={disabled}
              onClick={() => void onRetryList()}
              className="shrink-0 rounded-md border border-input px-2 py-1 text-xs font-medium text-foreground hover:bg-muted disabled:opacity-50">
              Retry
            </button>
          )}
        </div>
      )}
      {!needle && hasMoreSessions && onLoadMore && (
        <button type="button" disabled={disabled || isLoadingMoreSessions}
          onClick={() => void onLoadMore()}
          className="min-h-10 w-full rounded-lg border border-input px-3 text-sm hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50">
          {isLoadingMoreSessions ? "Loading more conversations…" : "Load more conversations"}
        </button>
      )}
      {page?.has_more && (
        <button type="button" disabled={disabled || loading}
          onClick={() => void search(page.hits[page.hits.length - 1])}
          className="min-h-10 rounded-lg border border-input px-3 text-sm disabled:opacity-50">
          Next page
        </button>
      )}
      {hybridPage?.has_more && (
        <button type="button" disabled={disabled || loading}
          onClick={() => void search(undefined, hybridPage.hits[hybridPage.hits.length - 1])}
          className="min-h-10 rounded-lg border border-input px-3 text-sm disabled:opacity-50">
          Next page
        </button>
      )}
    </div>
  );
}

export function KarenCopilotConsumerChat({
  onOpenAgents,
  fileExplorerPluginId,
  onOpenProviderSettings,
}: {
  onOpenAgents?: () => void;
  fileExplorerPluginId?: string;
  onOpenProviderSettings?: () => void;
}) {
  const {
    currentSession,
    strictInitialSession,
    workspaceRunId,
    sessions,
    totalSessionCount,
    hasMoreSessions = false,
    isLoadingMoreSessions = false,
    sessionsListError = null,
    createNewSession,
    loadSession,
    refreshSessions,
    loadMoreSessions,
    updateSessionTitle,
    deleteSessionWithOutcome,
    isLoadingSessions,
    error: sessionError,
  } = useSession();
  const [modelRequest, setModelRequest] = useState<ComposerModelRequest>(null);
  const [runBusy, setRunBusy] = useState(false);
  const busyRef = useRef(false);
  const handleBusyChange = useCallback((busy: boolean) => {
    const wasBusy = busyRef.current;
    busyRef.current = busy;
    setRunBusy(busy);
    if (wasBusy && !busy && !strictInitialSession && typeof refreshSessions === "function") {
      void refreshSessions();
    }
  }, [refreshSessions, strictInitialSession]);
  const handleModelRequest = useCallback((request: ComposerModelRequest) => {
    if (!busyRef.current) setModelRequest(request);
  }, []);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [recallOpen, setRecallOpen] = useState(false);
  const [recallLoading, setRecallLoading] = useState(false);
  const [recallRefreshing, setRecallRefreshing] = useState(false);
  const [recallError, setRecallError] = useState<string | null>(null);
  const [recallBrief, setRecallBrief] = useState<ConversationRecallBrief | null>(null);
  const { user, isAuthenticated } = useAuth();
  const [navigationError, setNavigationError] = useState<string | null>(null);
  const [navigationBusy, setNavigationBusy] = useState(false);
  const [manageOpen, setManageOpen] = useState(false);
  const [editingTitle, setEditingTitle] = useState(false);
  const [deleteConfirm, setDeleteConfirm] = useState(false);
  const [titleDraft, setTitleDraft] = useState("");
  const [managedConversationId, setManagedConversationId] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const historyButtonRef = useRef<HTMLButtonElement>(null);
  const recallButtonRef = useRef<HTMLButtonElement>(null);
  const recallRequestSeqRef = useRef(0);
  const pendingRef = useRef(false);

  useEffect(() => {
    if (historyOpen) inputRef.current?.focus();
  }, [historyOpen]);

  useEffect(() => {
    recallRequestSeqRef.current += 1;
    setModelRequest(null);
    setManageOpen(false);
    setEditingTitle(false);
    setDeleteConfirm(false);
    setTitleDraft("");
    setManagedConversationId(null);
    setRecallOpen(false);
    setRecallLoading(false);
    setRecallRefreshing(false);
    setRecallError(null);
    setRecallBrief(null);
  }, [currentSession?.id, user?.tenant_id, user?.user_id, isAuthenticated]);

  const closeRecall = useCallback(() => {
    setRecallOpen(false);
    recallButtonRef.current?.focus();
  }, []);

  const loadRecallBrief = useCallback(async (conversationId: string) => {
    if (!isAuthenticated || !user) {
      setRecallError("Verify your account before opening a resumption brief.");
      return;
    }
    const scope = captureApiPrincipalScope(user.tenant_id, user.user_id);
    if (!scope) {
      setRecallError("Verify your account before opening a resumption brief.");
      return;
    }
    const seq = ++recallRequestSeqRef.current;
    setRecallLoading(true);
    setRecallError(null);
    try {
      const response = await apiClient.get<ConversationRecallBrief>(
        `/api/conversations/${conversationId}/recall`,
        scope,
      );
      if (seq !== recallRequestSeqRef.current || !isCurrentApiPrincipalScope(scope)) {
        return;
      }
      setRecallBrief(response);
    } catch {
      if (seq === recallRequestSeqRef.current && isCurrentApiPrincipalScope(scope)) {
        setRecallError("Resumption brief is unavailable right now.");
      }
    } finally {
      if (seq === recallRequestSeqRef.current) {
        setRecallLoading(false);
      }
    }
  }, [isAuthenticated, user]);

  const refreshRecallBrief = useCallback(async (conversationId: string) => {
    if (!isAuthenticated || !user || recallRefreshing) return;
    const scope = captureApiPrincipalScope(user.tenant_id, user.user_id);
    if (!scope) {
      setRecallError("Verify your account before refreshing a summary.");
      return;
    }
    const seq = ++recallRequestSeqRef.current;
    setRecallRefreshing(true);
    setRecallError(null);
    try {
      const response = await apiClient.post<ConversationRecallBrief>(
        `/api/conversations/${conversationId}/recall/refresh`,
        {},
        {},
        scope,
      );
      if (seq !== recallRequestSeqRef.current || !isCurrentApiPrincipalScope(scope)) {
        return;
      }
      setRecallBrief(response);
      if (typeof refreshSessions === "function") {
        void refreshSessions();
      }
    } catch {
      if (seq === recallRequestSeqRef.current && isCurrentApiPrincipalScope(scope)) {
        setRecallError("Could not refresh conversation summary.");
      }
    } finally {
      if (seq === recallRequestSeqRef.current) {
        setRecallRefreshing(false);
      }
    }
  }, [isAuthenticated, recallRefreshing, refreshSessions, user]);

  const closeHistory = useCallback(() => {
    setHistoryOpen(false);
    historyButtonRef.current?.focus();
  }, []);

  const performNavigation = useCallback(async (operation: () => Promise<boolean | void>) => {
    if (pendingRef.current || busyRef.current) {
      if (busyRef.current) setNavigationError("Stop or finish the current run before changing conversations.");
      return;
    }
    pendingRef.current = true;
    setNavigationBusy(true);
    setNavigationError(null);
    try {
      const verified = await operation();
      if (verified === false) {
        setNavigationError("The requested conversation was not verified. Your conversation history remains open.");
        return;
      }
      closeHistory();
    } catch {
      setNavigationError("Conversation change could not be saved. Your current conversation is unchanged.");
    } finally {
      pendingRef.current = false;
      setNavigationBusy(false);
    }
  }, [closeHistory]);

  const saveTitle = useCallback(async () => {
    if (!currentSession || managedConversationId !== currentSession.id || pendingRef.current || busyRef.current) return;
    const title = titleDraft.trim();
    if (!title || title.length > 160) {
      setNavigationError("Use a conversation title between 1 and 160 characters.");
      return;
    }
    pendingRef.current = true;
    setNavigationBusy(true);
    setNavigationError(null);
    try {
      const saved = await updateSessionTitle(managedConversationId, title);
      if (saved !== true) {
        setNavigationError("Karen could not save the conversation title.");
        return;
      }
      setEditingTitle(false);
      setManageOpen(false);
    } catch {
      setNavigationError("Karen could not save the conversation title.");
    } finally {
      pendingRef.current = false;
      setNavigationBusy(false);
    }
  }, [currentSession, managedConversationId, titleDraft, updateSessionTitle]);

  const removeConversation = useCallback(async () => {
    if (!currentSession || managedConversationId !== currentSession.id || pendingRef.current || busyRef.current || !deleteConfirm) return;
    pendingRef.current = true;
    setNavigationBusy(true);
    setNavigationError(null);
    try {
      const result = await deleteSessionWithOutcome(managedConversationId);
      if (!result.deleted) {
        setNavigationError("Karen could not delete this conversation.");
        return;
      }
      setDeleteConfirm(false);
      setManageOpen(false);
      if (result.replacementCreated === false) {
        setNavigationError("Conversation deleted, but a new conversation could not be created. Start a new conversation to continue.");
      } else if (!result.historyRefreshed) {
        setNavigationError("Conversation deleted, but the history list could not be refreshed.");
      }
    } catch {
      setNavigationError("Karen could not delete this conversation.");
    } finally {
      pendingRef.current = false;
      setNavigationBusy(false);
    }
  }, [currentSession, managedConversationId, deleteConfirm, deleteSessionWithOutcome]);

  if (isLoadingSessions) {
    return (
      <div role="status" className="flex min-h-0 flex-1 items-center justify-center gap-2 text-sm text-muted-foreground">
        <Loader2 aria-hidden="true" className="h-4 w-4 animate-spin" />
        Loading conversations…
      </div>
    );
  }

  if (!currentSession) {
    return (
      <section aria-label="Start a Karen conversation" className="flex min-h-0 flex-1 flex-col items-center justify-center gap-4 p-4">
        <p role={sessionError || navigationError ? "alert" : "status"} className="max-w-md text-center text-sm text-muted-foreground">
          {navigationError || sessionError || "What would you like to work on?"}
        </p>
        {!strictInitialSession && (
          <>
            <button
              type="button"
              disabled={navigationBusy || runBusy}
              onClick={() => void performNavigation(createNewSession)}
              className="inline-flex min-h-11 items-center gap-2 rounded-xl bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50"
            >
              <Plus aria-hidden="true" className="h-4 w-4" />
              New conversation
            </button>
            <div className="w-full max-w-md">
              <ConversationDiscovery sessions={sessions} disabled={navigationBusy || runBusy}
                hasMoreSessions={hasMoreSessions} totalSessionCount={totalSessionCount}
                isLoadingMoreSessions={isLoadingMoreSessions} sessionsListError={sessionsListError}
                onLoadMore={loadMoreSessions} onRetryList={refreshSessions}
                inputId="karen-recover-conversation" label="Recover an existing conversation"
                groupLabel="Saved conversations"
                onOpen={id => void performNavigation(() => loadSession(id, { canonicalOnly: true }))} />
            </div>
          </>
        )}
      </section>
    );
  }

  return (
    <section data-kari-root data-testid="karen-copilot-consumer-chat" data-conversation-id={currentSession.id} aria-label="Karen conversation workspace"
      className="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
      <header className="flex min-h-14 shrink-0 items-center justify-between gap-3 border-b border-border/60 px-4">
        <div className="min-w-0">
          <h2 className="truncate text-sm font-semibold">{currentSession.title || "Conversation"}</h2>
          <p className="text-xs text-muted-foreground">Your space to think, create, and get things done</p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <div id="karen-rail-customize-menu" className="hidden xl:flex" aria-label="Customize conversation intelligence" />
          <span aria-hidden="true" className="hidden h-6 w-px bg-border xl:block" />
          {!strictInitialSession && (
            <>
            <button type="button" aria-label="Conversation options" aria-expanded={manageOpen}
              disabled={navigationBusy || runBusy}
              onClick={() => {
                const opening = !manageOpen;
                setManageOpen(opening);
                setEditingTitle(false);
                setDeleteConfirm(false);
                setTitleDraft(opening ? currentSession.title || "" : "");
                setManagedConversationId(opening ? currentSession.id : null);
              }}
              className="inline-flex h-11 w-11 items-center justify-center rounded-xl border border-input hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50">
              <MoreHorizontal aria-hidden="true" className="h-4 w-4" />
            </button>
            <button type="button" ref={recallButtonRef} disabled={navigationBusy || runBusy}
              aria-label="Resume brief" aria-expanded={recallOpen}
              aria-controls={recallOpen ? "karen-copilot-recall" : undefined}
              onClick={() => {
                if (busyRef.current || pendingRef.current) return;
                const opening = !recallOpen;
                setRecallOpen(opening);
                if (opening) {
                  void loadRecallBrief(currentSession.id);
                }
              }}
              className="inline-flex min-h-11 items-center gap-2 rounded-xl border border-input px-3 text-sm hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50">
              <FileText aria-hidden="true" className="h-4 w-4" />
              <span className="hidden md:inline">Resume brief</span>
            </button>
            <button type="button" ref={historyButtonRef} disabled={navigationBusy || runBusy}
              aria-label="Find conversations" aria-expanded={historyOpen}
              aria-controls={historyOpen ? "karen-copilot-history" : undefined}
              onClick={() => { if (!busyRef.current && !pendingRef.current) setHistoryOpen(open => !open); }}
              className="inline-flex min-h-11 items-center gap-2 rounded-xl border border-input px-3 text-sm hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50">
              <Search aria-hidden="true" className="h-4 w-4" />
              <span className="hidden sm:inline">Conversations</span>
            </button>
            <button type="button" aria-label="New conversation" title="New conversation"
              disabled={navigationBusy || runBusy} onClick={() => void performNavigation(createNewSession)}
              className="inline-flex h-11 w-11 items-center justify-center rounded-xl border border-input hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50">
              <Plus aria-hidden="true" className="h-4 w-4" />
            </button>
            </>
          )}
        </div>
      </header>
      {navigationError && <p role="alert" className="border-b border-destructive/40 px-4 py-2 text-sm text-destructive">{navigationError}</p>}
      {!strictInitialSession && manageOpen && (
        <section aria-label="Conversation options" className="shrink-0 border-b border-border/60 bg-background px-4 py-3">
          {!editingTitle && !deleteConfirm && (
            <div className="flex flex-wrap gap-2">
              <button type="button" disabled={navigationBusy || runBusy}
                onClick={() => { setEditingTitle(true); setTitleDraft(currentSession.title || ""); }}
                className="min-h-11 rounded-lg border border-input px-3 text-sm">Rename conversation</button>
              <button type="button" disabled={navigationBusy || runBusy}
                onClick={() => setDeleteConfirm(true)}
                className="min-h-11 rounded-lg border border-destructive/50 px-3 text-sm text-destructive">
                Delete conversation
              </button>
            </div>
          )}
          {editingTitle && (
            <form onSubmit={event => { event.preventDefault(); void saveTitle(); }}
              className="flex flex-wrap items-end gap-2">
              <label className="flex min-w-0 flex-1 flex-col gap-1 text-xs font-medium">
                Conversation title
                <input aria-label="Conversation title" value={titleDraft} maxLength={160}
                  onChange={event => setTitleDraft(event.target.value)}
                  className="min-h-11 rounded-lg border border-input bg-background px-3 text-sm" />
              </label>
              <button type="submit" disabled={navigationBusy || runBusy || !titleDraft.trim()}
                className="min-h-11 rounded-lg bg-primary px-3 text-sm text-primary-foreground disabled:opacity-50">
                Save title
              </button>
              <button type="button" onClick={() => setEditingTitle(false)} disabled={navigationBusy}
                className="min-h-11 rounded-lg border border-input px-3 text-sm">Cancel</button>
            </form>
          )}
          {deleteConfirm && (
            <div role="group" aria-label="Confirm conversation deletion" className="space-y-2">
              <p className="text-sm">Delete this conversation and its saved messages? This cannot be undone.</p>
              <div className="flex flex-wrap gap-2">
                <button type="button" disabled={navigationBusy || runBusy}
                  onClick={() => void removeConversation()}
                  className="min-h-11 rounded-lg bg-destructive px-3 text-sm text-destructive-foreground disabled:opacity-50">
                  Confirm delete
                </button>
                <button type="button" disabled={navigationBusy} onClick={() => setDeleteConfirm(false)}
                  className="min-h-11 rounded-lg border border-input px-3 text-sm">Keep conversation</button>
              </div>
            </div>
          )}
        </section>
      )}
      {!strictInitialSession && historyOpen && (
        <section id="karen-copilot-history" aria-label="Conversation history"
          onKeyDown={event => {
            if (event.key === "Escape") {
              event.preventDefault();
              closeHistory();
            }
          }}
          className="shrink-0 border-b border-border/60 bg-background px-4 py-3">
          <ConversationDiscovery sessions={sessions} currentId={currentSession.id}
            hasMoreSessions={hasMoreSessions} totalSessionCount={totalSessionCount}
            isLoadingMoreSessions={isLoadingMoreSessions} sessionsListError={sessionsListError}
            onLoadMore={loadMoreSessions} onRetryList={refreshSessions}
            disabled={navigationBusy || runBusy} inputId="karen-copilot-history-search"
            label="Find a conversation" groupLabel="Matching conversations" inputRef={inputRef}
            onOpen={id => void performNavigation(() => loadSession(id, { canonicalOnly: true }))} />
        </section>
      )}
      {!strictInitialSession && recallOpen && (
        <section id="karen-copilot-recall" aria-label="Conversation resumption brief"
          onKeyDown={event => {
            if (event.key === "Escape") {
              event.preventDefault();
              closeRecall();
            }
          }}
          className="max-h-72 shrink-0 space-y-3 overflow-y-auto border-b border-border/60 bg-background px-4 py-3 text-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold">Work resumption brief</h3>
              <p className="text-xs text-muted-foreground">
                {recallBrief?.execution_notice ||
                  "Read-only resumption summary. Opening or refreshing this view does not repeat any previous tool call, schedule, or agent run."}
              </p>
            </div>
            <div className="flex items-center gap-2">
              {recallBrief?.status === "ready" && (
                <button type="button" disabled={recallLoading || recallRefreshing}
                  onClick={() => void refreshRecallBrief(currentSession.id)}
                  className="min-h-9 rounded-lg border border-input px-2.5 text-xs font-medium hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50">
                  {recallRefreshing ? "Refreshing summary…" : "Refresh summary"}
                </button>
              )}
              <button type="button" onClick={closeRecall}
                className="min-h-9 rounded-lg border border-input px-2.5 text-xs font-medium hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring">
                Close
              </button>
            </div>
          </div>
          {recallLoading ? (
            <p role="status" className="text-xs text-muted-foreground">Loading resumption brief…</p>
          ) : recallError ? (
            <div role="alert" className="flex items-center justify-between gap-2 text-xs text-destructive">
              <span>{recallError}</span>
              <button type="button" onClick={() => void loadRecallBrief(currentSession.id)}
                className="rounded-md border border-input px-2 py-1 text-xs font-medium text-foreground hover:bg-muted">
                Retry
              </button>
            </div>
          ) : recallBrief ? (
            recallBrief.status === "empty" ? (
              <div className="space-y-1 text-xs text-muted-foreground">
                <p role="status">No saved messages yet.</p>
                {recallBrief.unsent_draft.present && (
                  <p>{recallBrief.outstanding_work[0]?.summary}</p>
                )}
              </div>
            ) : (
              <div className="grid gap-2 text-xs sm:grid-cols-2">
                {recallBrief.last_verified_objective && (
                  <div>
                    <p className="font-medium text-foreground">Last verified objective</p>
                    <p className="text-muted-foreground">{recallBrief.last_verified_objective.text}</p>
                  </div>
                )}
                {recallBrief.subjects.length > 0 && (
                  <div>
                    <p className="font-medium text-foreground">Subjects</p>
                    <p className="text-muted-foreground">{recallBrief.subjects.join(" · ")}</p>
                  </div>
                )}
                {recallBrief.verified_outcomes.length > 0 && (
                  <div>
                    <p className="font-medium text-foreground">Verified outcomes</p>
                    <ul className="space-y-1 text-muted-foreground">
                      {recallBrief.verified_outcomes.map(item => (
                        <li key={item.source_message_id}>
                          <span className="font-medium text-foreground">Verified: </span>
                          {item.summary}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {recallBrief.assistant_recommendations.length > 0 && (
                  <div>
                    <p className="font-medium text-foreground">Suggested next steps (not executed)</p>
                    <ul className="space-y-1 text-muted-foreground">
                      {recallBrief.assistant_recommendations.map(item => (
                        <li key={item.source_message_id}>{item.text}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {recallBrief.outstanding_work.length > 0 && (
                  <div>
                    <p className="font-medium text-foreground">Outstanding work</p>
                    <ul className="space-y-1 text-muted-foreground">
                      {recallBrief.outstanding_work.map((item, idx) => (
                        <li key={`${item.kind}-${item.source_message_id ?? idx}`}>{item.summary}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {recallBrief.blockers.length > 0 && (
                  <div>
                    <p className="font-medium text-foreground">Blockers</p>
                    <ul className="space-y-1 text-muted-foreground">
                      {recallBrief.blockers.map(item => (
                        <li key={item.source_message_id}>{item.summary}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {recallBrief.user_decisions.length > 0 && (
                  <div>
                    <p className="font-medium text-foreground">User decisions</p>
                    <ul className="space-y-1 text-muted-foreground">
                      {recallBrief.user_decisions.map(item => (
                        <li key={item.source_message_id}>{item.text}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )
          ) : null}
        </section>
      )}
      <KarenCopilotChat
        key={currentSession.id}
        conversationId={currentSession.id}
        modelControls={
          <section data-testid="karen-copilot-model-discovery"
            aria-label="Conversation model preferences"
            className="shrink-0 border-b border-border/60 bg-background/80 px-3 py-1.5 sm:px-4">
            <details className="group">
              <summary className="flex min-h-9 cursor-pointer list-none items-center justify-between gap-2 text-xs text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring">
                <span className="truncate">
                  <span className="font-medium text-foreground">Model:</span>{" "}
                  {modelRequest
                    ? `${modelRequest.provider} / ${modelRequest.model}`
                    : "Automatic (Karen default)"}
                </span>
                <span className="shrink-0 rounded-md border border-border/70 px-2 py-0.5 text-[11px] font-medium text-foreground">
                  Model settings
                </span>
              </summary>
              <div className="mt-2 border-t border-border/50 pt-3 pb-1">
                <fieldset disabled={runBusy} className="min-w-0 disabled:opacity-60">
                  <legend className="sr-only">Model preferences</legend>
                  <KarenComposerRuntimeCatalog
                    selection={modelRequest}
                    onSelectionChange={handleModelRequest}
                    onOpenProviders={onOpenProviderSettings}
                  />
                </fieldset>
                {modelRequest && (
                  <p role="status" data-testid="karen-pending-model-preference"
                    className="mt-2 text-xs text-muted-foreground">
                    Requested for upcoming messages: {modelRequest.provider} / {modelRequest.model}.
                    Karen determines and reports the actual executor.
                  </p>
                )}
                {runBusy && (
                  <p role="status" className="mt-2 text-xs text-muted-foreground">
                    Model changes are unavailable while Karen is processing this message.
                  </p>
                )}
              </div>
            </details>
          </section>
        }
        preferredProvider={modelRequest?.provider ?? null}
        preferredModel={modelRequest?.model ?? null}
        workspaceRunId={workspaceRunId}
        onOpenAgents={strictInitialSession ? undefined : onOpenAgents}
        fileExplorerPluginId={strictInitialSession ? undefined : fileExplorerPluginId}
        onBusyChange={handleBusyChange}
        onStartNewConversation={strictInitialSession
          ? undefined : () => performNavigation(createNewSession)}
      />
    </section>
  );
}
