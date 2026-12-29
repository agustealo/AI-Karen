"use client";

/**
 * One canonical draft owner: authenticated ConversationRuntimeGateway.
 * No localStorage, SDK checkpoint, or transcript write. Server-side CAS
 * revisions protect multiple tabs/users from stale writes.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { apiClient, ApiError } from "@/lib/api";

export const MAX_DRAFT_ATTACHMENTS = 12;
export type DraftAttachment = { source_id: string; revision: string };
export type AttachmentSubmissionSnapshot = Readonly<{
  submissionId: string;
  attachmentReferences: ReadonlyArray<Readonly<DraftAttachment>>;
}>;
type DraftRecord = { text: string; revision: number; attachment_references: DraftAttachment[] };

// Describe a contiguous edit relative to the last acknowledged server value.
function draftEdit(base: string, value: string) {
  let start = 0;
  while (start < base.length && start < value.length && base[start] === value[start]) start++;
  let end = base.length;
  let tail = value.length;
  while (end > start && tail > start && base[end - 1] === value[tail - 1]) {
    end--;
    tail--;
  }
  return { start, end, insert: value.slice(start, tail) };
}

export function reconcileDraftText(base: string, local: string, remote: string): string | null {
  if (local === remote || remote === base) return local;
  if (local === base) return remote;
  const a = draftEdit(base, local);
  const b = draftEdit(base, remote);
  // Insertions at the same boundary are ambiguous.
  if (a.start === b.start || !(a.end <= b.start || b.end <= a.start)) return null;
  const [first, second] = a.start < b.start ? [a, b] : [b, a];
  return base.slice(0, first.start) + first.insert +
    base.slice(first.end, second.start) + second.insert + base.slice(second.end);
}
export type RetainedRetryDraft = Readonly<{
  submissionId: string;
  text: string;
  attachmentReferences: ReadonlyArray<Readonly<DraftAttachment>>;
}>;

export function retryIdentity(submissionId: string): { revision: number; next: string } | null {
  const match = /^(?:draft-v1-([1-9][0-9]{0,15})|draft-v2-([1-9][0-9]{0,15})-([a-f0-9]{64}))$/.exec(submissionId);
  if (!match) return null;
  const revision = Number(match[1] ?? match[2]);
  if (!Number.isSafeInteger(revision) || revision >= Number.MAX_SAFE_INTEGER - 1) return null;
  return { revision, next: match[3] ? "draft-v2-" + (revision + 1) + "-" + match[3] : "draft-v1-" + (revision + 1) };
}

async function attachmentDigest(selection: DraftAttachment[]): Promise<string> {
  // Python canonical compact sorted-key JSON. Preserve array order.
  const bytes = new TextEncoder().encode(JSON.stringify(selection.map(
    ({ revision, source_id }) => ({ revision, source_id }),
  )));
  const digest = await globalThis.crypto.subtle.digest("SHA-256", bytes);
  if (digest.byteLength !== 32) throw new Error("Invalid digest");
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
}

function validAttachments(value: unknown): value is DraftAttachment[] {
  if (!Array.isArray(value) || value.length > MAX_DRAFT_ATTACHMENTS) return false;
  const seen = new Set<string>();
  return value.every((ref: unknown) => {
    if (!ref || typeof ref !== "object" || Array.isArray(ref)) return false;
    const item = ref as Record<string, unknown>;
    if (Object.keys(item).length !== 2 ||
        typeof item.source_id !== "string" ||
        !/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/.test(item.source_id) ||
        typeof item.revision !== "string" || !/^[a-f0-9]{64}$/.test(item.revision) ||
        seen.has(item.source_id)) return false;
    seen.add(item.source_id);
    return true;
  });
}

function sameAttachments(a: DraftAttachment[], b: DraftAttachment[]): boolean {
  return a.length === b.length && a.every((ref, i) =>
    ref.source_id === b[i].source_id && ref.revision === b[i].revision);
}
export type DraftStatus = "loading" | "ready" | "conflict" | "unavailable";
const MAX_CHARS = 65536;
const MAX_BYTES = 262144;
const SAVE_DELAY = 450;
const RECOVERY_DELAY_MS = 10000;

function validDraft(value: unknown): value is DraftRecord {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const result = value as Record<string, unknown>;
  return typeof result.text === "string" &&
    result.text.length <= MAX_CHARS &&
    new TextEncoder().encode(result.text).length <= MAX_BYTES &&
    typeof result.revision === "number" &&
    Number.isSafeInteger(result.revision) && result.revision >= 0 &&
    validAttachments(result.attachment_references);
}

export function useKarenPersistedDraft(conversationId: string) {
  const [draft, setDraft] = useState("");
  const [attachments, setAttachments] = useState<DraftAttachment[]>([]);
  const attachmentsRef = useRef<DraftAttachment[]>([]);
  const [status, setStatusState] = useState<DraftStatus>("loading");
  // Async submit preparation must observe failure/conflict synchronously,
  // rather than rely on a status value captured by an earlier render.
  const statusRef = useRef<DraftStatus>("loading");
  const setStatus = useCallback((next: DraftStatus) => {
    statusRef.current = next;
    setStatusState(next);
  }, []);
  const [synced, setSynced] = useState(false);
  const [failureStatus, setFailureStatus] = useState<number | null>(null);
  const [version, setVersion] = useState(0);
  const textRef = useRef("");
  const revisionRef = useRef<number | null>(null);
  const baselineRef = useRef<DraftRecord | null>(null);
  const reconciliationAttempts = useRef(0);
  const dirtyRef = useRef(false);
  const busyRef = useRef(false);
  const activeRef = useRef(false);
  const generationRef = useRef(0);
  // Parallel focus/interval reads may complete out of order. Invalidate all
  // older reads after each new read or confirmed write.
  const readSequenceRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  // Reuse the existing CAS write when Submit races with the debounce timer.
  // Do not create a second draft store or submit before an authenticated ack.
  const pendingSaveRef = useRef<Promise<boolean> | null>(null);
  // Notifications contain only a revision. Draft content stays in the
  // authenticated PostgreSQL-backed conversation repository.
  const draftChannelRef = useRef<BroadcastChannel | null>(null);

  const endpoint = "/api/conversations/" + encodeURIComponent(conversationId) + "/draft";

  const readText = useCallback(() => textRef.current, []);
  const updateAttachments = useCallback((value: DraftAttachment[]) => {
    if (!activeRef.current || !validAttachments(value) ||
        sameAttachments(value, attachmentsRef.current)) return;
    const next = value.map(ref => ({ ...ref }));
    attachmentsRef.current = next;
    dirtyRef.current = true;
    setAttachments(next);
    setSynced(false);
    setVersion(v => v + 1);
  }, []);

  const announceRevision = useCallback((revision: number) => {
    try {
      draftChannelRef.current?.postMessage({ revision });
    } catch {
      // Cross-tab notification is best-effort; the verified CAS receipt
      // remains authoritative even when this browser feature fails.
    }
  }, []);

  const setText = useCallback((value: string) => {
    if (typeof value !== "string" || value.length > MAX_CHARS ||
        new TextEncoder().encode(value).length > MAX_BYTES) {
      return;
    }
    // CopilotKit may emit an unchanged controlled value when a completed run
    // rehydrates the composer. An identical value is not a new user edit:
    // marking it dirty would schedule a redundant CAS write (including an
    // empty draft after a confirmed clear), advancing the server revision
    // before the user's next actual follow-up.
    if (value === textRef.current) return;
    textRef.current = value;
    dirtyRef.current = true;
    setSynced(false);
    setDraft(value);
    setVersion(v => v + 1);
  }, []);

  // A suggested prompt must not replace any user text (including whitespace),
  // selected references or pending CAS edits. Recheck the live draft owner,
  // not just the render snapshot used to enable the menu button.
  const prepareEmptyDraft = useCallback((value: string): boolean => {
    if (!activeRef.current || statusRef.current !== "ready" ||
        revisionRef.current === null || dirtyRef.current || busyRef.current ||
        pendingSaveRef.current !== null || textRef.current !== "" ||
        attachmentsRef.current.length !== 0 || typeof value !== "string" ||
        !value.trim() || value.length > MAX_CHARS ||
        new TextEncoder().encode(value).length > MAX_BYTES) return false;
    setText(value);
    return true;
  }, [setText]);

  const refresh = useCallback(async (force = false): Promise<boolean> => {
    if (!activeRef.current || busyRef.current ||
        (dirtyRef.current && !force)) return false;
    const generation = generationRef.current;
    const readSequence = ++readSequenceRef.current;
    try {
      const response: unknown = await apiClient.get<DraftRecord>(endpoint + "?include_attachments=true");
      if (!activeRef.current || generationRef.current !== generation ||
          readSequenceRef.current !== readSequence) return false;
      if (!validDraft(response)) throw new Error("Invalid server draft receipt");
      if (dirtyRef.current && !force) return false;
      const saved = response as DraftRecord;
      const knownRevision = revisionRef.current;
      if (knownRevision !== null && saved.revision < knownRevision) {
        // Canonical storage must never appear to roll its revision backward.
        // Report unavailability, rather than leave an explicit reload stuck.
        throw new Error("Canonical draft revision regressed");
      }
      if (knownRevision !== null && saved.revision === knownRevision &&
          !dirtyRef.current && (textRef.current !== saved.text ||
            !sameAttachments(attachmentsRef.current, saved.attachment_references))) {
        throw new Error("Canonical draft changed without a new revision");
      }
      revisionRef.current = saved.revision;
      baselineRef.current = saved;
      reconciliationAttempts.current = 0;
      textRef.current = saved.text;
      attachmentsRef.current = saved.attachment_references;
      setAttachments(saved.attachment_references);
      dirtyRef.current = false;
      setDraft(saved.text);
      setSynced(true);
      setStatus("ready");
      setFailureStatus(null);
      return true;
    } catch (error) {
      if (!activeRef.current || generationRef.current !== generation ||
          readSequenceRef.current !== readSequence) return false;
      // Never pass off a local draft as saved after an API failure.
      setStatus("unavailable");
      setFailureStatus(error instanceof ApiError ? error.status : error instanceof TypeError ? -1 : null);
      setSynced(false);
      return false;
    }
  }, [endpoint, setStatus]);

  useEffect(() => {
    activeRef.current = true;
    generationRef.current += 1;
    readSequenceRef.current += 1;
    revisionRef.current = null;
    baselineRef.current = null;
    reconciliationAttempts.current = 0;
    textRef.current = "";
    dirtyRef.current = false;
    busyRef.current = false;
    setDraft("");
    attachmentsRef.current = [];
    setAttachments([]);
    pendingSaveRef.current = null;
    setSynced(false);
    setStatus("loading");
    setFailureStatus(null);
    void refresh(true);
    // A healthy, unchanged composer must not generate network traffic while
    // idle. Refresh only on a real foreground transition or a peer's CAS.
    const effectGeneration = generationRef.current;
    let resumeQueued = false;
    const onResume = () => {
      if (document.hidden || dirtyRef.current || resumeQueued) return;
      resumeQueued = true;
      queueMicrotask(() => {
        resumeQueued = false;
        if (activeRef.current && generationRef.current === effectGeneration &&
            !document.hidden && !dirtyRef.current) {
          void refresh(false);
        }
      });
    };
    window.addEventListener("focus", onResume);
    document.addEventListener("visibilitychange", onResume);

    // The channel never carries draft text, user identity or credentials.
    // Every notification causes an authenticated canonical reread, not a
    // client-side overwrite or a CopilotKit model submission.
    if (typeof BroadcastChannel !== "undefined") {
      try {
        const channel = new BroadcastChannel("karen-composer-draft:" + conversationId);
        draftChannelRef.current = channel;
        channel.onmessage = (event: MessageEvent<unknown>) => {
          const payload = event.data;
          if (!payload || typeof payload !== "object" || Array.isArray(payload)) return;
          const revision = (payload as Record<string, unknown>).revision;
          if (typeof revision !== "number" || !Number.isSafeInteger(revision) ||
              revision < 0 || revisionRef.current === null ||
              revision <= revisionRef.current || document.hidden ||
              dirtyRef.current || busyRef.current) return;
          void refresh(false);
        };
      } catch {
        // No BroadcastChannel support: focus and visibility refresh still work.
        draftChannelRef.current = null;
      }
    }

    return () => {
      activeRef.current = false;
      generationRef.current += 1;
      readSequenceRef.current += 1;
      abortRef.current?.abort();
      window.removeEventListener("focus", onResume);
      document.removeEventListener("visibilitychange", onResume);
      draftChannelRef.current?.close();
      draftChannelRef.current = null;
      // Clear private transient input on unmount/logout, never mirror in storage.
      textRef.current = "";
      attachmentsRef.current = [];
      revisionRef.current = null;
      baselineRef.current = null;
      reconciliationAttempts.current = 0;
      dirtyRef.current = false;
    };
  }, [conversationId, refresh, setStatus]);

  // A proxy 502 or network rejection does not prove a write failed:
  // PostgreSQL may have committed the CAS before its HTTP receipt was lost.
  // Never replay that mutation. An authenticated readback is the only safe
  // way to acknowledge its exact intended text and next revision.
  const commitDraftWrite = useCallback(async (
    intendedText: string, expectedRevision: number, signal: AbortSignal,
    intendedAttachments: DraftAttachment[],
  ): Promise<DraftRecord> => {
    try {
      const receipt: unknown = await apiClient.put<DraftRecord>(
        endpoint, { text: intendedText, expected_revision: expectedRevision,
          attachment_references: intendedAttachments },
        { signal },
      );
      if (!validDraft(receipt) || receipt.text !== intendedText ||
          receipt.revision !== expectedRevision + 1 ||
          !sameAttachments(receipt.attachment_references, intendedAttachments)) {
        throw new Error("Invalid draft CAS receipt");
      }
      return receipt;
    } catch (error) {
      if (signal.aborted ||
          !(error instanceof TypeError ||
            (error instanceof ApiError && [502, 503, 504].includes(error.status)))) {
        throw error;
      }
      // A stale/foreign/different-revision result is NOT an acknowledgement.
      // Fail closed if the read is unavailable or cannot prove this write.
      let saved: unknown;
      try {
        saved = await apiClient.get<DraftRecord>(endpoint + "?include_attachments=true");
      } catch {
        throw error;
      }
      if (!validDraft(saved) || saved.text !== intendedText ||
          saved.revision !== expectedRevision + 1 ||
          !sameAttachments(saved.attachment_references, intendedAttachments)) {
        throw error;
      }
      return saved;
    }
  }, [endpoint]);

  const save = useCallback(async (): Promise<boolean> => {
    if (!activeRef.current || !dirtyRef.current ||
        busyRef.current || revisionRef.current === null) return false;
    busyRef.current = true;
    const generation = generationRef.current;
    const sentText = textRef.current;
    const sentAttachments = attachmentsRef.current;
    const expectedRevision = revisionRef.current;
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      const response = await commitDraftWrite(
        sentText, expectedRevision, controller.signal, sentAttachments,
      );
      if (!activeRef.current || generationRef.current !== generation ||
          controller.signal.aborted) return false;
      revisionRef.current = response.revision;
      baselineRef.current = response;
      reconciliationAttempts.current = 0;
      readSequenceRef.current += 1;
      announceRevision(response.revision);
      if (textRef.current === sentText && sameAttachments(attachmentsRef.current, sentAttachments)) {
        dirtyRef.current = false;
        setSynced(true);
      } else {
        // A new edit arrived while the previous write was pending.
        // Keep it unsynced, then drain it with the new revision.
        setVersion(v => v + 1);
      }
      setStatus("ready");
      setFailureStatus(null);
      return true;
    } catch (error) {
      if (!activeRef.current || generationRef.current !== generation ||
          controller.signal.aborted) return false;
      if (error instanceof ApiError && error.status === 409 &&
          baselineRef.current && reconciliationAttempts.current < 2) {
        // Rebase only unambiguous edits against an authenticated newer revision.
        reconciliationAttempts.current += 1;
        try {
          const remote: unknown = await apiClient.get<DraftRecord>(endpoint + "?include_attachments=true");
          if (!activeRef.current || generationRef.current !== generation ||
              controller.signal.aborted) return false;
          const base = baselineRef.current;
          if (base && validDraft(remote) && remote.revision > expectedRevision) {
            const merged = reconcileDraftText(base.text, textRef.current, remote.text);
            const localRefs = attachmentsRef.current;
            const localUnchanged = sameAttachments(localRefs, base.attachment_references);
            const remoteUnchanged = sameAttachments(remote.attachment_references, base.attachment_references);
            const same = sameAttachments(localRefs, remote.attachment_references);
            if (merged !== null && (localUnchanged || remoteUnchanged || same) &&
                merged.length <= MAX_CHARS && new TextEncoder().encode(merged).length <= MAX_BYTES) {
              const refs = localUnchanged ? remote.attachment_references : localRefs;
              baselineRef.current = remote;
              revisionRef.current = remote.revision;
              readSequenceRef.current += 1;
              textRef.current = merged;
              attachmentsRef.current = refs;
              setDraft(merged);
              setAttachments(refs);
              const saved = merged === remote.text && sameAttachments(refs, remote.attachment_references);
              dirtyRef.current = !saved;
              setSynced(saved);
              setStatus("ready");
              setFailureStatus(null);
              if (!saved) setVersion(v => v + 1);
              return saved;
            }
          }
        } catch {
          // Preserve local input if the authenticated readback fails.
        }
        if (!activeRef.current || generationRef.current !== generation ||
            controller.signal.aborted) return false;
      }
      setSynced(false);
      setStatus(error instanceof ApiError && error.status === 409 ?
        "conflict" : "unavailable");
      setFailureStatus(error instanceof ApiError ? error.status : error instanceof TypeError ? -1 : null);
      return false;
    } finally {
      if (abortRef.current === controller) abortRef.current = null;
      if (generationRef.current === generation) busyRef.current = false;
    }
  }, [commitDraftWrite, announceRevision, endpoint, setStatus]);

  const startSave = useCallback((): Promise<boolean> => {
    if (pendingSaveRef.current) return pendingSaveRef.current;
    // Clear pendingSaveRef inside the same async completion frame BEFORE
    // returning so an awaiter (e.g. Enter/Send flushSubmission) that resumes
    // and immediately triggers a follow-up CAS save never receives the
    // already-resolved prior promise.
    const pending: Promise<boolean> = save().finally(() => {
      if (pendingSaveRef.current === pending) pendingSaveRef.current = null;
    });
    pendingSaveRef.current = pending;
    return pending;
  }, [save]);

  useEffect(() => {
    if (status !== "ready" || !dirtyRef.current) return;
    const timeout = window.setTimeout(() => void startSave(), SAVE_DELAY);
    return () => window.clearTimeout(timeout);
  }, [draft, version, startSave, status]);

  const clearBeforeSubmit = useCallback(async (submittedText: string): Promise<boolean> => {
    if (!activeRef.current || busyRef.current || dirtyRef.current ||
        revisionRef.current === null || attachmentsRef.current.length > 0 || !submittedText.trim()) {
      return false;
    }
    if (textRef.current.trim() !== submittedText.trim()) {
      if (textRef.current === "") {
        textRef.current = submittedText;
      } else {
        return false;
      }
    }
    busyRef.current = true;
    const generation = generationRef.current;
    const originalText = textRef.current;
    const expectedRevision = revisionRef.current;
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      const response = await commitDraftWrite(
        "", expectedRevision, controller.signal, [],
      );
      if (!activeRef.current || generationRef.current !== generation ||
          controller.signal.aborted) return false;
      revisionRef.current = response.revision;
      baselineRef.current = response;
      reconciliationAttempts.current = 0;
      readSequenceRef.current += 1;
      announceRevision(response.revision);
      if (attachmentsRef.current.length === 0 && (textRef.current === originalText || textRef.current === "")) {
        textRef.current = "";
        dirtyRef.current = false;
        setDraft("");
        setSynced(true);
      } else {
        // Concurrent editing during the durable clear remains unsent and
        // will be saved under the new revision after the clear completes.
        setVersion(v => v + 1);
      }
      setStatus("ready");
      setFailureStatus(null);
      return true;
    } catch (error) {
      if (activeRef.current && generationRef.current === generation &&
          !controller.signal.aborted) {
        setSynced(false);
        setStatus(error instanceof ApiError && error.status === 409 ?
          "conflict" : "unavailable");
        setFailureStatus(error instanceof ApiError ? error.status : error instanceof TypeError ? -1 : null);
      }
      return false;
    } finally {
      if (abortRef.current === controller) abortRef.current = null;
      if (generationRef.current === generation) busyRef.current = false;
    }
  }, [commitDraftWrite, announceRevision, setStatus]);

  const flushSubmission = useCallback(async (
    submittedText: string, legacyOptimisticClear: boolean,
    expectedAttachments: DraftAttachment[] = [],
  ): Promise<boolean> => {
    // Enter is a real user gesture, not permission to skip persistence.
    // Flush an edited draft immediately and await a verified CAS receipt
    // before deriving an original submission identity or the legacy clear.
    if (!activeRef.current || revisionRef.current === null ||
        !sameAttachments(attachmentsRef.current, expectedAttachments) ||
        !submittedText.trim()) {
      return false;
    }
    const generation = generationRef.current;
    // Only the legacy path tolerates a synchronous SDK optimistic clear.
    // Governed submission must match the actual composer, never reconstruct
    // a retired or concurrently replaced draft from stale callback text.
    if (textRef.current.trim() !== submittedText.trim()) {
      if (legacyOptimisticClear && textRef.current === "") {
        textRef.current = submittedText;
        dirtyRef.current = true;
      } else {
        return false;
      }
    }
    // Drain any in-flight autosave and any trailing pending dirty state whose
    // trimmed content still matches this exact submission (e.g. rapid typing
    // before Enter, or a trailing newline echo), without ever overwriting a
    // genuinely different follow-up edit.
    for (let pass = 0; pass < 3; pass++) {
      const pending = pendingSaveRef.current;
      if (pending) {
        const ok = await pending;
        if (!ok) return false;
      }
      if (!activeRef.current || generationRef.current !== generation ||
          !sameAttachments(attachmentsRef.current, expectedAttachments)) return false;
      if (textRef.current.trim() !== submittedText.trim()) {
        if (legacyOptimisticClear && textRef.current === "") {
          textRef.current = submittedText;
          dirtyRef.current = true;
        } else {
          return false;
        }
      }
      if (!dirtyRef.current) break;
      const ok = await startSave();
      if (!ok) return false;
      if (!activeRef.current || generationRef.current !== generation ||
          busyRef.current || !sameAttachments(attachmentsRef.current, expectedAttachments)) {
        return false;
      }
      if (!dirtyRef.current) break;
      if (textRef.current.trim() !== submittedText.trim()) {
        if (legacyOptimisticClear && textRef.current === "") {
          textRef.current = submittedText;
          dirtyRef.current = false;
          break;
        }
        return false;
      }
    }
    if (!activeRef.current || generationRef.current !== generation ||
        busyRef.current || !sameAttachments(attachmentsRef.current, expectedAttachments)) {
      return false;
    }
    if (dirtyRef.current) {
      if (!legacyOptimisticClear) return false;
      if (textRef.current === "" || textRef.current.trim() === submittedText.trim()) {
        textRef.current = submittedText;
        dirtyRef.current = false;
      } else {
        return false;
      }
    }
    return textRef.current.trim() === submittedText.trim();
  }, [startSave]);

  const prepareSubmission = useCallback(async (submittedText: string): Promise<boolean> => {
    if (!await flushSubmission(submittedText, true)) return false;
    return clearBeforeSubmit(submittedText);
  }, [flushSubmission, clearBeforeSubmit]);

  // Governed admission binds the original saved revision to the run.
  // Do not clear or advance this revision in the browser: the transcript
  // transaction retires it only after the completed pair is durable.
  const prepareRevisionSubmission = useCallback(async (
    submittedText: string,
  ): Promise<string | null> => {
    const generation = generationRef.current;
    if (!await flushSubmission(submittedText, false)) return null;
    const revision = revisionRef.current;
    if (!activeRef.current || generationRef.current !== generation ||
        busyRef.current || dirtyRef.current || attachmentsRef.current.length > 0 ||
        textRef.current.trim() !== submittedText.trim() ||
        revision === null || revision < 1 || revision > Number.MAX_SAFE_INTEGER - 1) return null;
    return "draft-v1-" + revision;
  }, [flushSubmission]);

  // Staged v2 preparation only. The controller must separately establish
  // explicit server protocol support before using this submission snapshot.
  // Existing v1 and legacy methods remain text-only.
  const prepareAttachmentSubmission = useCallback(async (
    submittedText: string, expected: DraftAttachment[],
  ): Promise<AttachmentSubmissionSnapshot | null> => {
    if (statusRef.current !== "ready" || !validAttachments(expected) || expected.length === 0) {
      return null;
    }
    const generation = generationRef.current;
    const selection = expected.map(({ source_id, revision }) => ({ source_id, revision }));
    if (!await flushSubmission(submittedText, false, selection)) return null;
    const revision = revisionRef.current;
    const savedText = textRef.current;
    const sequence = readSequenceRef.current;
    const stillCurrent = () => activeRef.current && generationRef.current === generation &&
      statusRef.current === "ready" && !busyRef.current && !dirtyRef.current &&
      revisionRef.current === revision && readSequenceRef.current === sequence &&
      textRef.current === savedText && savedText.trim() === submittedText.trim() &&
      sameAttachments(attachmentsRef.current, selection);
    if (revision === null || revision < 1 || revision > Number.MAX_SAFE_INTEGER - 1 ||
        !stillCurrent()) return null;
    try {
      const hex = await attachmentDigest(selection);
      if (!stillCurrent()) return null;
      return Object.freeze({
        submissionId: "draft-v2-" + revision + "-" + hex,
        attachmentReferences: Object.freeze(selection.map(item => Object.freeze(item))),
      });
    } catch {
      // No insecure or guessed digest fallback on an unsupported browser.
      return null;
    }
  }, [flushSubmission]);

  // Retry preparation is deliberately read-only here. Never flush an edit
  // or use an optimistic local revision to reconstruct a failed identity.
  const readRetainedRetryDraft = useCallback(async (
    expectedSubmissionId?: string,
  ): Promise<RetainedRetryDraft | null> => {
    if (expectedSubmissionId && !retryIdentity(expectedSubmissionId)) return null;
    const generation = generationRef.current;
    if (!await refresh(false) || generationRef.current !== generation) return null;
    const sequence = readSequenceRef.current;
    const revision = revisionRef.current;
    const text = textRef.current;
    const selection = attachmentsRef.current.map(ref => ({ ...ref }));
    const current = () => activeRef.current && generationRef.current === generation &&
      readSequenceRef.current === sequence && statusRef.current === "ready" &&
      !busyRef.current && !dirtyRef.current && revisionRef.current === revision &&
      textRef.current === text && sameAttachments(attachmentsRef.current, selection);
    if (revision === null || !Number.isSafeInteger(revision) || revision < 1 ||
        revision >= Number.MAX_SAFE_INTEGER - 1 || !current() || !text.trim() ||
        text.trim().length > 10000 || !validAttachments(selection)) return null;
    try {
      const submissionId = selection.length
        ? "draft-v2-" + revision + "-" + await attachmentDigest(selection)
        : "draft-v1-" + revision;
      if (!current() || (expectedSubmissionId && submissionId !== expectedSubmissionId)) return null;
      return Object.freeze({
        submissionId, text,
        attachmentReferences: Object.freeze(selection.map(ref => Object.freeze(ref))),
      });
    } catch {
      return null;
    }
  }, [refresh]);

  const refreshSubmittedDraft = useCallback(async (): Promise<boolean> => {
    // Preserve a newer unsent edit; the regular CAS path owns its recovery.
    return await refresh(false);
  }, [refresh]);

  const readVerifiedDraftRevision = useCallback((): { revision: number; isEmpty: boolean } | null => {
    if (!activeRef.current || statusRef.current !== "ready" ||
        busyRef.current || dirtyRef.current || revisionRef.current === null) {
      return null;
    }
    return {
      revision: revisionRef.current,
      isEmpty: textRef.current.trim() === "" && attachmentsRef.current.length === 0,
    };
  }, []);

  // Clear ONLY a draft whose verified server revision and attachment digest
  // still match an independently attested completed submission. Never clear
  // a newer revision or local unsent edits.
  const clearConsumedDraft = useCallback(async (
    consumedSubmissionId: string,
  ): Promise<"not_matching" | "cleared" | "failed"> => {
    const parsed = retryIdentity(consumedSubmissionId);
    if (!parsed || !activeRef.current || statusRef.current !== "ready" ||
        busyRef.current || dirtyRef.current || revisionRef.current === null) {
      return "failed";
    }
    if (revisionRef.current !== parsed.revision) return "not_matching";
    if (textRef.current === "" && attachmentsRef.current.length === 0) return "not_matching";
    const generation = generationRef.current;
    const sequence = readSequenceRef.current;
    const expectedRevision = parsed.revision;
    const originalText = textRef.current;
    const originalAttachments = attachmentsRef.current.map(ref => ({ ...ref }));
    let currentSubmissionId: string;
    try {
      currentSubmissionId = originalAttachments.length
        ? "draft-v2-" + expectedRevision + "-" + await attachmentDigest(originalAttachments)
        : "draft-v1-" + expectedRevision;
    } catch {
      return "failed";
    }
    if (!activeRef.current || generationRef.current !== generation ||
        readSequenceRef.current !== sequence || statusRef.current !== "ready" ||
        busyRef.current || dirtyRef.current || revisionRef.current !== expectedRevision ||
        textRef.current !== originalText ||
        !sameAttachments(attachmentsRef.current, originalAttachments)) {
      return "failed";
    }
    if (currentSubmissionId !== consumedSubmissionId) return "not_matching";
    busyRef.current = true;
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      const response = await commitDraftWrite(
        "", expectedRevision, controller.signal, [],
      );
      if (!activeRef.current || generationRef.current !== generation ||
          controller.signal.aborted) return "failed";
      revisionRef.current = response.revision;
      baselineRef.current = response;
      reconciliationAttempts.current = 0;
      readSequenceRef.current += 1;
      announceRevision(response.revision);
      if (textRef.current === originalText &&
          sameAttachments(attachmentsRef.current, originalAttachments)) {
        textRef.current = "";
        attachmentsRef.current = [];
        dirtyRef.current = false;
        setDraft("");
        setAttachments([]);
        setSynced(true);
      } else {
        // Concurrent user edit arrived during the CAS clear; keep it unsent.
        setVersion(v => v + 1);
      }
      setStatus("ready");
      setFailureStatus(null);
      return "cleared";
    } catch (error) {
      if (activeRef.current && generationRef.current === generation &&
          !controller.signal.aborted) {
        setSynced(false);
        setStatus(error instanceof ApiError && error.status === 409 ?
          "conflict" : "unavailable");
        setFailureStatus(error instanceof ApiError ? error.status : error instanceof TypeError ? -1 : null);
      }
      return "failed";
    } finally {
      if (abortRef.current === controller) abortRef.current = null;
      if (generationRef.current === generation) busyRef.current = false;
    }
  }, [commitDraftWrite, announceRevision, setStatus]);

  const retry = useCallback(() => {
    if (!activeRef.current || status !== "unavailable" || busyRef.current) return;

    if (dirtyRef.current) {
      // Keep unsent edits intact and retry the existing revision-fenced write.
      // After an initial read outage, recover the canonical CAS baseline
      // without overwriting text composed during the outage.
      if (revisionRef.current === null) {
        busyRef.current = true;
        const generation = generationRef.current;
        const sequence = ++readSequenceRef.current;
        void (async () => {
          try {
            const response: unknown = await apiClient.get<DraftRecord>(endpoint + "?include_attachments=true");
            if (!activeRef.current || generationRef.current !== generation ||
                readSequenceRef.current !== sequence) return;
            if (!validDraft(response)) throw new Error("Invalid server draft receipt");
            const saved = response as DraftRecord;
            revisionRef.current = saved.revision;
            baselineRef.current = saved;
            if ((saved.text !== "" && saved.text !== textRef.current) ||
                (saved.attachment_references.length > 0 &&
                  !sameAttachments(saved.attachment_references, attachmentsRef.current))) {
              setStatus("conflict");
              setSynced(false);
              return;
            }
            if (saved.text === textRef.current &&
                sameAttachments(saved.attachment_references, attachmentsRef.current)) {
              dirtyRef.current = false;
              setSynced(true);
            } else {
              // Local input is still dirty. Its first save must use the
              // retrieved server revision, never a fabricated zero.
              setSynced(false);
              setVersion(v => v + 1);
            }
            setFailureStatus(null);
            setStatus("ready");
          } catch (error) {
            if (activeRef.current && generationRef.current === generation &&
                readSequenceRef.current === sequence) {
              setStatus("unavailable");
              setFailureStatus(error instanceof ApiError ? error.status : error instanceof TypeError ? -1 : null);
              setSynced(false);
            }
          } finally {
            if (generationRef.current === generation) busyRef.current = false;
          }
        })();
        return;
      }
      setStatus("ready");
      setVersion(v => v + 1);
      return;
    }

    // An initial read failure has no revision. A later clean refresh failure
    // also needs an authenticated reread, never a pretend "saved" receipt.
    setStatus("loading");
    void refresh(false);
  }, [refresh, status, setStatus]);

  // Retry transient transport failures without replacing local input.
  // Authorization failures and unresolved conflicts remain explicit.
  useEffect(() => {
    if (status !== "unavailable" || failureStatus === null ||
        ![-1, 502, 503, 504].includes(failureStatus)) return;
    // The same unavailable state can persist after a failed retry. An interval
    // keeps recovery armed even when a retry fails or the document is hidden.
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") retry();
    }, RECOVERY_DELAY_MS);
    return () => window.clearInterval(timer);
  }, [status, failureStatus, retry, version]);

  // Conflict refresh explicitly replaces the local draft. Never do this
  // automatically while unsent edits may still be present.
  const discardAndReload = useCallback(() => {
    if (status !== "conflict" && status !== "unavailable") return;
    dirtyRef.current = false;
    setStatus("loading");
    void refresh(true);
  }, [refresh, status, setStatus]);

  return {
    draft, setText, readText, prepareEmptyDraft, attachments, updateAttachments, status, synced, failureStatus,
    clearBeforeSubmit, clearConsumedDraft, prepareSubmission, prepareRevisionSubmission, prepareAttachmentSubmission,
    refreshSubmittedDraft, readRetainedRetryDraft, readVerifiedDraftRevision, retry, discardAndReload,
  };
}
