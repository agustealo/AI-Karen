"use client";

import { useAgent } from "@copilotkit/react-core/v2";
import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";

import { apiClient } from "@/lib/api";
import {
  KarenVerifiedHistoryProvider,
  parseKarenVerifiedHistory,
  type VerifiedHistoryParts,
} from "./KarenCopilotVerifiedHistory";


/**
 * This is an interaction adapter, not an alternate conversation store.
 * The canonical conversation repository owns user/tenant scope, order,
 * message contents, and durable writes.
 */
type KarenOwnedThreadResponse = {
  threadId: string;
  messages: KarenOwnedHistoryMessage[];
  replayEvents?: unknown;
  recovery_run?: unknown;
  attachment_draft_submission?: unknown;
  text_only?: unknown;
  continuation_authorized?: unknown;
  omitted_rich_message_count?: unknown;
  history_window_has_older?: unknown;
  history_window_message_limit?: unknown;
  // KUX-03: set when the conversation restored but at least one execution
  // receipt could not be verified and was withheld.
  history_degraded?: unknown;
  unattested_message_count?: unknown;
};

type KarenRecoveredTranscript = {
  conversationId: string;
  messages: KarenCopilotTextMessage[];
  omittedEntries: number;
  pageOffset: number;
  hasMore: boolean;
  nextOffset: number | null;
  revision: string | null;
};

// The canonical history endpoint bounds the original response to 2 MiB.
// Formatting adds labels and separators. Never silently truncate evidence.
const MAX_RECOVERED_CLIPBOARD_BYTES = 2 * 1024 * 1024;

export function formatRecoveredConversationText(
  messages: readonly KarenCopilotTextMessage[],
): string {
  return messages.map(message =>
    (message.role === "user" ? "You" : "Karen") + ":\n" + message.content,
  ).join("\n\n");
}

type KarenOwnedTranscriptResponse = {
  threadId: string;
  messages: KarenOwnedHistoryMessage[];
  read_only: true;
  text_only: true;
  omitted_entries: number;
  page_offset?: number;
  has_more?: boolean;
  next_offset?: number | null;
  conversation_updated_at?: string;
};

function verifiedTranscriptPage(
  recovery: KarenOwnedTranscriptResponse,
  conversationId: string,
  offset: number,
  expectedRevision: string | null = null,
): KarenRecoveredTranscript {
  if (recovery.threadId !== conversationId ||
      recovery.read_only !== true || recovery.text_only !== true ||
      !Number.isInteger(recovery.omitted_entries) ||
      recovery.omitted_entries < 0 || recovery.omitted_entries > 500) {
    throw new Error("Recovery transcript identity or mode mismatch");
  }
  const pageOffset = recovery.page_offset ?? 0;
  const hasMore = recovery.has_more ?? false;
  // The parent timestamp can detect some concurrent edits, not all history
  // mutations. Every displayed page still requires fresh owner verification.
  const revision = recovery.conversation_updated_at ?? null;
  if (pageOffset !== offset || typeof hasMore !== "boolean" ||
      (revision !== null && (typeof revision !== "string" ||
        revision.length === 0 || revision.length > 100)) ||
      (expectedRevision !== null && revision !== expectedRevision) ||
      (offset > 0 && revision === null) ||
      (hasMore && (revision === null || recovery.next_offset !== offset + 500)) ||
      (!hasMore && recovery.next_offset !== undefined &&
        recovery.next_offset !== null)) {
    throw new Error("Recovery transcript page integrity mismatch");
  }
  return {
    conversationId,
    messages: toCopilotTextMessages(recovery.messages),
    omittedEntries: recovery.omitted_entries,
    pageOffset,
    hasMore,
    nextOffset: hasMore ? offset + 500 : null,
    revision,
  };
}

// These are frontend descriptions of the proxy's fixed, non-sensitive
// history failure categories. They provide a meaningful support diagnostic
// without exposing raw provider errors, saved metadata or hidden card data.
const HISTORY_REPLAY_DIAGNOSTICS: Readonly<Record<string, string>> = {
  HISTORY_REPLAY_LIMIT: "Saved history exceeds the supported rich replay window.",
  HISTORY_PRESENTATION_INCOMPLETE: "A saved presentation was not completely captured.",
  HISTORY_PRESENTATION_INVALID: "A saved presentation failed verification.",
  HISTORY_RICH_UNSUPPORTED: "A saved rich format is not supported for complete replay.",
  HISTORY_MESSAGE_INVALID: "A saved message failed canonical validation.",
  HISTORY_ATTESTATION_MISSING: "A saved runtime receipt lacks completed-run attestation.",
  HISTORY_ATTESTATION_MISMATCH: "A saved runtime receipt or activity failed attestation.",
  HISTORY_EVENT_INVALID: "A saved replay event failed validation.",
  HISTORY_REPLAY_INVALID: "The saved rich replay payload failed validation.",
};

// The history gate owns the sole SDK agent registration for this conversation.
// Children consume the same instance; a second useAgent call with the same ID
// causes CopilotKitCore.registerProxiedAgent to reject the duplicate.
type RecoveryRun = {
  runId: string; submissionId: string | null;
  status: "running" | "cancelling" | "interrupted" | "orphaned";
};

function parseRecoveryRun(value: unknown): RecoveryRun | null {
  // The legacy, non-governed history projection has no run ledger.
  // Governed history requires the field at the server-side proxy.
  if (value === undefined || value === null) return null;
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new Error("Invalid run recovery observation");
  }
  const run = value as Record<string, unknown>;
  const validId = (id: unknown): id is string =>
    typeof id === "string" && /^[A-Za-z0-9_-]{1,100}$/.test(id);
  if (!validId(run.runId) || (run.submissionId !== null && !validId(run.submissionId)) ||
      typeof run.status !== "string" ||
      !["running", "cancelling", "interrupted", "orphaned"].includes(run.status)) {
    throw new Error("Invalid run recovery observation");
  }
  return {
    runId: run.runId, submissionId: run.submissionId as string | null,
    status: run.status as RecoveryRun["status"],
  };
}

type ScopedAgentRegistration = ReturnType<typeof useAgent> & {
  refreshVerifiedHistory: () => Promise<boolean>;
  recoveryRun: RecoveryRun | null;
  revisionBoundSubmission: boolean;
  attachmentDraftSubmission: boolean;
};
const ScopedAgentContext = createContext<ScopedAgentRegistration | null>(null);

export function useKarenScopedAgent(): ScopedAgentRegistration {
  const registration = useContext(ScopedAgentContext);
  if (!registration) {
    throw new Error("CopilotKit conversation agent is unavailable outside its verified history gate");
  }
  return registration;
}

/** One private local UI agent per owned conversation, all routing to Karen default runtime. */
export function karenScopedAgentId(conversationId: string): string {
  return "karen-" + conversationId;
}

export type KarenOwnedHistoryMessage = {
  id: string;
  role: string;
  content: string;
};

export type KarenCopilotTextMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
};

export function toCopilotTextMessages(
  messages: KarenOwnedHistoryMessage[],
): KarenCopilotTextMessage[] {
  if (!Array.isArray(messages)) {
    throw new Error("Canonical conversation history is unavailable");
  }
  if (messages.length > 500) {
    throw new Error("Canonical conversation history exceeds the text limit");
  }
  const ids = new Set<string>();
  return messages.map((message) => {
    if (!message || (message.role !== "user" && message.role !== "assistant") ||
        typeof message.id !== "string" || !message.id.trim() ||
        message.id.length > 200 || ids.has(message.id) ||
        typeof message.content !== "string" || message.content.length > 65536) {
      throw new Error("Canonical conversation history contains an invalid message");
    }
    ids.add(message.id);
    return {
      id: message.id,
      role: message.role,
      content: message.content,
    };
  });
}

/** Only an explicit, authenticated, attested backend response can resume text-only chat. */
export function validatedKarenTextContinuation(
  snapshot: KarenOwnedThreadResponse,
  conversationId: string,
): KarenCopilotTextMessage[] {
  if (snapshot.threadId !== conversationId ||
      snapshot.text_only !== true ||
      snapshot.continuation_authorized !== true ||
      !Array.isArray(snapshot.replayEvents) ||
      snapshot.replayEvents.length !== 0 ||
      !Number.isInteger(snapshot.omitted_rich_message_count) ||
      (snapshot.omitted_rich_message_count as number) < 0 ||
      (snapshot.omitted_rich_message_count as number) > 500 ||
      typeof snapshot.history_window_has_older !== "boolean" ||
      snapshot.history_window_message_limit !== 500 ||
      !Array.isArray(snapshot.messages) ||
      (snapshot.history_window_has_older && snapshot.messages.length !== 500)) {
    throw new Error("Attested text-only continuation was not authorized");
  }
  return toCopilotTextMessages(snapshot.messages);
}

/**
 * Hold the v2 chat mount until Karen confirms the selected conversation
 * actually belongs to the signed-in user. Never replace failed history
 * retrieval with an empty thread or SDK-local fallback.
 *
 * The SDK's default connect/history operation is not enabled in Karen yet.
 * This is the supported v2 manual-hydration seam for the eventual cutover;
 * replay and rich-presentation parity are separate acceptance gates.
 */
export function KarenCopilotHistoryGate({
  conversationId,
  children,
  onStartNewConversation,
  feedbackControlsEnabled = false,
  onOpenTasks,
  onOpenCronJobs,
  onAutomationCommitted,
}: {
  conversationId: string;
  children: ReactNode;
  feedbackControlsEnabled?: boolean;
  /** Only canonical SessionProvider navigation; never copies an SDK thread. */
  onStartNewConversation?: () => Promise<void>;
  onOpenTasks?: () => void;
  onOpenCronJobs?: () => void;
  onAutomationCommitted?: () => void;
}) {
  const registration = useAgent({
    agentId: karenScopedAgentId(conversationId),
    runtimeAgentId: "default",
    threadId: conversationId,
  });
  const { agent, isReady } = registration;
  const [loaded, setLoaded] = useState<string | null>(null);
  const [recoveryRun, setRecoveryRun] = useState<RecoveryRun | null>(null);
  const [revisionBoundSubmission, setRevisionBoundSubmission] = useState(false);
  const [attachmentDraftSubmission, setAttachmentDraftSubmission] = useState(false);
  const [checkingRecovery, setCheckingRecovery] = useState(false);
  const recoveryCheckInFlight = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const [retryAttempt, setRetryAttempt] = useState(0);
  const [verifiedParts, setVerifiedParts] = useState<VerifiedHistoryParts>(new Map());
  const [transcript, setTranscript] = useState<KarenRecoveredTranscript | null>(null);
  const [copyStatus, setCopyStatus] = useState<string | null>(null);
  const [copyBusy, setCopyBusy] = useState(false);
  const [pageBusy, setPageBusy] = useState(false);
  const [pageStatus, setPageStatus] = useState<string | null>(null);
  const [textContinuationActive, setTextContinuationActive] = useState(false);
  const [continuationWindowHasOlder, setContinuationWindowHasOlder] = useState(false);
  const [textContinuationStatus, setTextContinuationStatus] = useState<string | null>(null);
  const [historyDegradedNotice, setHistoryDegradedNotice] = useState<string | null>(null);
  // Explicit click is required per mount. A normal history GET cannot enter
  // this mode or trigger a provider run.
  const textContinuationRequested = useRef(false);
  const continuationConversationId = useRef(conversationId);
  const recoveryGeneration = useRef(0);
  const restoreHistoryRef = useRef<(() => Promise<boolean>) | null>(null);
  const onAutomationCommittedRef = useRef(onAutomationCommitted);
  onAutomationCommittedRef.current = onAutomationCommitted;
  const seenAutomationTaskIds = useRef<Set<string>>(new Set());
  const historyInitializedRef = useRef(false);
  const refreshVerifiedHistory = useCallback(async () => {
    return await restoreHistoryRef.current?.() ?? false;
  }, []);

  useEffect(() => {
    recoveryGeneration.current += 1;
    seenAutomationTaskIds.current.clear();
    historyInitializedRef.current = false;
    // A user's explicit decision to omit rich history is for exactly one
    // conversation. Never carry that authorization into another thread.
    if (continuationConversationId.current !== conversationId) {
      continuationConversationId.current = conversationId;
      textContinuationRequested.current = false;
    }
    if (!isReady) return;
    let cancelled = false;
    setLoaded(null);
    setRecoveryRun(null);
    setRevisionBoundSubmission(false);
    setAttachmentDraftSubmission(false);
    setCheckingRecovery(false);
    recoveryCheckInFlight.current = false;
    setError(null);
    setVerifiedParts(new Map());
    setTranscript(null);
    setCopyStatus(null);
    setCopyBusy(false);
    setPageBusy(false);
    setPageStatus(null);
    setTextContinuationActive(false);
    setContinuationWindowHasOlder(false);
    setTextContinuationStatus(null);

    // Run events merely trigger another authenticated read; they do not
    // authorize a client CUSTOM event as a saved execution receipt.
    let unsubscribe: (() => void) | undefined;
    let restoring = false;
    // A run can finalize while its prior canonical read is still in flight.
    // Coalesce repeated notifications into one additional authorized read.
    // Never display the earlier snapshot if a newer notification is queued.
    let restoreQueued = false;
    const restore = async (): Promise<boolean> => {
      if (cancelled) return false;
      if (restoring) {
        restoreQueued = true;
        return false;
      }
      restoring = true;
      let restored = false;
      try {
        do {
          restoreQueued = false;
          try {
            // Authorization-sensitive read. Never reuse process-local UI
            // bootstrap cache across account or tenant transitions.
            const textMode = textContinuationRequested.current;
            const snapshot = await apiClient.get<KarenOwnedThreadResponse>(
              "/api/copilotkit/threads/" + conversationId + "/messages" +
                (textMode ? "?view=continuation" : ""),
            );
            if (cancelled) return false;
            if (snapshot.threadId !== conversationId || !Array.isArray(snapshot.messages)) {
              throw new Error("Conversation history identity mismatch");
            }
            // Complete rich replay and explicitly requested text continuation
            // are independent backend-attested contracts. Text mode never
            // treats omitted rich content as restored or as a tool capability.
            const pendingRun = parseRecoveryRun(snapshot.recovery_run);
            const messages = textMode
              ? validatedKarenTextContinuation(snapshot, conversationId)
              : toCopilotTextMessages(snapshot.messages);
            const parts = textMode ? new Map() : parseKarenVerifiedHistory(
              snapshot.replayEvents ?? [], messages,
            );
            if (restoreQueued) continue;
            const newAutomationIds: string[] = [];
            for (const partList of parts.values()) {
              for (const part of partList) {
                if (part.type !== "automation_receipt") continue;
                const taskId = typeof part.value.task_id === "string" ? part.value.task_id : "";
                if (taskId && !seenAutomationTaskIds.current.has(taskId)) {
                  seenAutomationTaskIds.current.add(taskId);
                  newAutomationIds.push(taskId);
                }
              }
            }
            if (historyInitializedRef.current && newAutomationIds.length > 0) {
              onAutomationCommittedRef.current?.();
            }
            historyInitializedRef.current = true;
            agent.setMessages(messages);
            setRecoveryRun(pendingRun);
            // The governed proxy requires the recovery_run field. The
            // legacy projection never supplies it. Both governed contracts
            // ship together; admission independently enforces the revision.
            const governedSubmission = Object.hasOwn(snapshot, "recovery_run");
            setRevisionBoundSubmission(governedSubmission);
            setAttachmentDraftSubmission(governedSubmission && snapshot.attachment_draft_submission === true);
            setVerifiedParts(parts);
            setTextContinuationActive(textMode);
            setContinuationWindowHasOlder(
              textMode && snapshot.history_window_has_older === true,
            );
            setTextContinuationStatus(null);
            setTranscript(null);
            setError(null);
            setHistoryDegradedNotice(
              snapshot.history_degraded === true
                ? "Restored from durable history. " +
                  (typeof snapshot.unattested_message_count === "number" &&
                   Number.isInteger(snapshot.unattested_message_count) &&
                   snapshot.unattested_message_count > 0
                    ? String(snapshot.unattested_message_count) + " "
                    : "Some ") +
                  "execution receipt(s) could not be verified and were withheld. " +
                  "Saved text is shown without cards, citations, attachments or tool activity."
                : null,
            );
            setLoaded(conversationId);
            restored = true;
          } catch (error: unknown) {
            if (cancelled || restoreQueued) continue;
            setAttachmentDraftSubmission(false);
            const status = error && typeof error === "object" && "status" in error
              ? (error as { status?: unknown }).status : undefined;
            const details = error && typeof error === "object" && "details" in error
              ? (error as { details?: unknown }).details : undefined;
            const errorCode = details && typeof details === "object" &&
              !Array.isArray(details) && "error_code" in details
              ? (details as { error_code?: unknown }).error_code : undefined;
            const reason = typeof errorCode === "string" &&
              Object.hasOwn(HISTORY_REPLAY_DIAGNOSTICS, errorCode)
                ? HISTORY_REPLAY_DIAGNOSTICS[errorCode] : null;
            const possibleCorrelation = details && typeof details === "object" &&
              !Array.isArray(details) && "correlation_id" in details
                ? (details as { correlation_id?: unknown }).correlation_id : null;
            const supportId = typeof possibleCorrelation === "string" &&
              /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(possibleCorrelation)
                ? possibleCorrelation : null;
            // A proxy 502/503 is not evidence that saved rich content cannot
            // replay. Distinguish explicit connection failures from canonical
            // replay failures before offering a second, read-only history GET.
            const backendUnavailable = (status === 502 || status === 503) &&
              (errorCode === "BACKEND_UPSTREAM_UNAVAILABLE" ||
               errorCode === "BACKEND_TARGET_NOT_CONFIGURED");
            // Other 502 responses may mean the bounded replay exceeds 500
            // messages; 503 may mean the event journal is unavailable. Those
            // remain eligible only for an independent owner-verified text view.
            // Never recover 401/404.
            const continuationDenied = textContinuationRequested.current;
            if (continuationDenied) {
              textContinuationRequested.current = false;
              setTextContinuationActive(false);
              setContinuationWindowHasOlder(false);
            }
            const replayUnsupported = !backendUnavailable && (
              continuationDenied ||
              status === 409 || status === 502 || status === 503 || (
                error instanceof Error && /^Unsupported verified /.test(error.message)
              )
            );
            if (replayUnsupported) {
              // A fresh authenticated request to the canonical owned snapshot
              // is the only authority for text recovery. Never reuse an
              // unverified snapshot, invent messages, or mutate the SDK agent.
              try {
                const recovery = await apiClient.get<KarenOwnedTranscriptResponse>(
                  "/api/copilotkit/threads/" + conversationId + "/messages?view=transcript",
                );
                if (cancelled || restoreQueued) continue;
                setTranscript(verifiedTranscriptPage(recovery, conversationId, 0));
              } catch {
                if (cancelled || restoreQueued) continue;
                setTranscript(null);
              }
            } else {
              setTranscript(null);
            }
            setHistoryDegradedNotice(null);
            if (!cancelled && !restoreQueued) {
              if (continuationDenied) {
                setTextContinuationStatus(
                  "Karen could not authorize text-only continuation. Verified saved text remains read-only.",
                );
              }
              setError(backendUnavailable
                ? "Karen's backend is unavailable. Saved conversation history could not be verified or opened. Retry when the connection returns."
                : replayUnsupported
                  ? "This conversation contains content that Karen cannot faithfully restore in this chat yet. No partial conversation was opened. Verified saved text may be viewed read-only below when available." +
                    (reason ? " Reason: " + reason : "") +
                    (reason && supportId ? " Support reference: " + supportId : "")
                  : "Karen could not verify or restore this conversation.");
              restored = false;
            }
          }
        } while (restoreQueued && !cancelled);
        return restored && !cancelled;
      } finally {
        restoring = false;
      }
    };

    // Subscribe only to the real, ready agent and only after installing
    // verified history. SDK finalization is a signal to reread Karen's
    // committed transcript, never permission to invent a terminal event.
    const start = async () => {
      const restored = await restore();
      if (!restored || cancelled || typeof agent.subscribe !== "function") return;
      const subscription = agent.subscribe({
        onRunFinalized: () => {
          if (!cancelled) void restore();
        },
        onRunFailed: () => {
          if (!cancelled) void restore();
        },
      });
      unsubscribe = subscription.unsubscribe;
    };
    restoreHistoryRef.current = restore;
    void start();

    return () => {
      cancelled = true;
      if (restoreHistoryRef.current === restore) restoreHistoryRef.current = null;
      recoveryGeneration.current += 1;
      unsubscribe?.();
    };
  }, [agent, conversationId, isReady, retryAttempt]);

  const loadRecoveredPage = async (offset: number) => {
    const previous = transcript;
    if (!previous || previous.conversationId !== conversationId || pageBusy ||
        !previous.revision || !Number.isInteger(offset) || offset < 0 ||
        offset > 100000 || offset % 500 !== 0 ||
        (offset !== previous.pageOffset - 500 &&
         offset !== previous.nextOffset)) return;

    const generation = recoveryGeneration.current;
    setPageBusy(true);
    setPageStatus(null);
    try {
      const page = await apiClient.get<KarenOwnedTranscriptResponse>(
        "/api/copilotkit/threads/" + conversationId +
        "/messages?view=transcript&offset=" + offset,
      );
      if (generation !== recoveryGeneration.current) return;
      const verified = verifiedTranscriptPage(
        page, conversationId, offset, previous.revision,
      );
      setTranscript(verified);
      setCopyStatus(null);
    } catch {
      if (generation === recoveryGeneration.current) {
        setPageStatus("Another transcript page could not be verified. The last verified page remains available.");
      }
    } finally {
      if (generation === recoveryGeneration.current) setPageBusy(false);
    }
  };

  const copyRecoveredText = async () => {
    if (!transcript || transcript.conversationId !== conversationId ||
        copyBusy || transcript.messages.length === 0) return;
    setCopyBusy(true);
    setCopyStatus(null);
    try {
      const text = formatRecoveredConversationText(transcript.messages);
      if (new TextEncoder().encode(text).byteLength > MAX_RECOVERED_CLIPBOARD_BYTES) {
        setCopyStatus("Verified conversation text exceeds the clipboard limit. Select the messages below to copy them manually.");
        return;
      }
      if (!navigator.clipboard?.writeText) {
        setCopyStatus("Clipboard unavailable. Select the messages below to copy them manually.");
        return;
      }
      await navigator.clipboard.writeText(text);
      setCopyStatus(
        (transcript.pageOffset > 0 || transcript.hasMore
          ? "Verified transcript page copied. "
          : "Verified conversation text copied. ") +
        "Start a new conversation and paste it there if you want Karen to use that context.",
      );
    } catch {
      setCopyStatus("Copy could not be confirmed. Select the messages below to copy them manually.");
    } finally {
      setCopyBusy(false);
    }
  };

  if (!isReady || (loaded !== conversationId && !error)) {
    return <p role="status" className="text-sm text-muted-foreground">Restoring conversation...</p>;
  }
  if (error) {
    const recovered = transcript?.conversationId === conversationId ? transcript : null;
    return (
      <div className="flex w-full min-w-0 flex-col items-start gap-3 p-3">
        <p role="alert" className="text-sm text-destructive">{error}</p>
        {recovered && (
          <section aria-label="Recovered read-only text transcript"
            data-testid="karen-read-only-transcript" className="w-full min-w-0 rounded-md border p-3">
            <h3 className="text-sm font-semibold">Saved conversation text</h3>
            <p className="mt-1 text-xs text-muted-foreground">
              This is a read-only, owner-verified text projection, not a restored
              chat. Rich cards, attachments, citations, and tool activity are
              not shown. Messages cannot be sent from this view. Copying text
              does not restore hidden cards, attachments, citations or tool
              results. A new conversation will not automatically inherit it.
              {recovered.revision && " Each page is owner-verified separately."}
              {recovered.omittedEntries > 0 &&
                ` ${recovered.omittedEntries} non-chat entries were withheld.`}
            </p>
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <button type="button" onClick={() => {
                textContinuationRequested.current = true;
                setRetryAttempt(attempt => attempt + 1);
              }} className="min-h-11 rounded-lg border border-input px-3 text-sm">
                {recovered.hasMore || recovered.pageOffset > 0
                  ? "Continue original conversation using recent verified text"
                  : "Continue original conversation with verified text only"}
              </button>
              <button type="button" disabled={copyBusy || pageBusy || recovered.messages.length === 0}
                onClick={() => void copyRecoveredText()}
                className="min-h-11 rounded-lg border border-input px-3 text-sm disabled:opacity-50">
                {copyBusy ? "Copying verified text…" : recovered.pageOffset > 0 || recovered.hasMore
                  ? "Copy this verified transcript page" : "Copy verified conversation text"}
              </button>
              {onStartNewConversation && (
                <button type="button" onClick={() => void onStartNewConversation()}
                  className="min-h-11 rounded-lg border border-input px-3 text-sm">
                  Start a new conversation
                </button>
              )}
            </div>
            {recovered.revision && (recovered.pageOffset > 0 || recovered.hasMore) && (
              <nav aria-label="Recovered transcript pages" className="mt-3 flex flex-wrap items-center gap-2">
                <span className="text-xs text-muted-foreground">
                  Saved entry page {recovered.pageOffset / 500 + 1}; only this page is displayed.
                </span>
                {recovered.pageOffset > 0 && (
                  <button type="button" disabled={pageBusy}
                    onClick={() => void loadRecoveredPage(recovered.pageOffset - 500)}
                    className="min-h-11 rounded-lg border border-input px-3 text-sm disabled:opacity-50">
                    Previous page
                  </button>
                )}
                {recovered.hasMore && recovered.nextOffset !== null && (
                  <button type="button" disabled={pageBusy}
                    onClick={() => void loadRecoveredPage(recovered.nextOffset!)}
                    className="min-h-11 rounded-lg border border-input px-3 text-sm disabled:opacity-50">
                    Next 500 saved entries
                  </button>
                )}
              </nav>
            )}
            {textContinuationStatus && <p role="status"
              data-testid="karen-text-continuation-status"
              className="mt-2 text-xs text-muted-foreground">{textContinuationStatus}</p>}
            {pageStatus && <p role="status" data-testid="karen-recovered-page-status"
              className="mt-2 text-xs text-muted-foreground">{pageStatus}</p>}
            {copyStatus && <p role="status" data-testid="karen-recovered-copy-status"
              className="mt-2 text-xs text-muted-foreground">{copyStatus}</p>}
            <ol className="mt-3 max-h-[65vh] space-y-3 overflow-y-auto"
              aria-label="Saved user and assistant messages">
              {recovered.messages.map(message => (
                <li key={message.id} className="min-w-0 rounded-md border p-2">
                  <p className="mb-1 text-xs font-semibold">
                    {message.role === "user" ? "You" : "Karen"}
                  </p>
                  <p className="whitespace-pre-wrap break-words text-sm">{message.content}</p>
                </li>
              ))}
            </ol>
          </section>
        )}
        <button type="button" className="rounded-md border border-input px-3 py-2 text-sm"
          onClick={() => setRetryAttempt(attempt => attempt + 1)}>
          Retry verified conversation
        </button>
      </div>
    );
  }
  return (
    <ScopedAgentContext.Provider value={{ ...registration, refreshVerifiedHistory, recoveryRun, revisionBoundSubmission, attachmentDraftSubmission }}>
      <KarenVerifiedHistoryProvider parts={verifiedParts} conversationId={conversationId}
        feedbackControlsEnabled={feedbackControlsEnabled && !textContinuationActive && !recoveryRun}
        onOpenTasks={onOpenTasks} onOpenCronJobs={onOpenCronJobs}>
        {recoveryRun && (
          <section aria-label="Saved run recovery" className="space-y-2 border-b border-border px-3 py-2">
            <p role="status" className="text-sm">
              Previous run: {recoveryRun.status}. Sending is blocked until saved run recovery is verified.
            </p>
            <p className="text-xs text-muted-foreground">Run reference: {recoveryRun.runId}</p>
            <button type="button" disabled={checkingRecovery} onClick={() => {
              if (recoveryCheckInFlight.current) return;
              recoveryCheckInFlight.current = true;
              setCheckingRecovery(true);
              const generation = recoveryGeneration.current;
              void refreshVerifiedHistory().finally(() => {
                if (generation !== recoveryGeneration.current) return;
                recoveryCheckInFlight.current = false;
                setCheckingRecovery(false);
              });
            }} className="rounded-md border border-input px-3 py-2 text-sm">
              {checkingRecovery ? "Checking saved run…" : "Refresh saved run and history"}
            </button>
          </section>
        )}
        {historyDegradedNotice && (
          <p role="status" data-testid="karen-history-degraded-banner"
            className="border-b border-border/60 px-4 py-2 text-xs text-muted-foreground">
            {historyDegradedNotice}
          </p>
        )}
        {textContinuationActive && (
          <p role="status" data-testid="karen-text-continuation-banner"
            className="border-b border-border/60 px-4 py-2 text-xs text-muted-foreground">
            You are continuing the original saved conversation using authenticated
            text only. Older cards, citations, attachments and tool activity were
            not replayed.
            {continuationWindowHasOlder && (
              " Only the most recent 500 saved messages are displayed. Older messages remain in Karen's canonical conversation; reopen this thread to browse paged read-only history."
            )}
            Karen verifies permissions and context again for each new request.
          </p>
        )}
        {children}
      </KarenVerifiedHistoryProvider>
    </ScopedAgentContext.Provider>
  );
}
