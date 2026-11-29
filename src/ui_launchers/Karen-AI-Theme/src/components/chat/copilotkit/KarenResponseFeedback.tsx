"use client";

import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { ThumbsDown, ThumbsUp } from "lucide-react";
import { ApiError, captureApiPrincipalScope, isCurrentApiPrincipalScope } from "@/lib/api";
import { AUTH_INVALIDATED_EVENT, AUTH_USER_UPDATED_EVENT } from "@/lib/auth-events";
import { readFeedback, submitFeedback, type FeedbackState, type FeedbackRating } from "@/lib/response-feedback-api";

type Props = { conversationId: string; messageId: string; tenantId: string; userId: string };
type View = { kind: "loading" | "unavailable" }
  | { kind: "saving" | "reconciling"; state: FeedbackState }
  | { kind: "ready"; state: FeedbackState; notice?: string };

export function KarenResponseFeedback({ conversationId, messageId, tenantId, userId }: Props) {
  const [view, setView] = useState<View>({ kind: "loading" });
  const active = useRef<AbortController | null>(null);
  const live = useRef(false);
  const invalidate = useCallback(() => {
    active.current?.abort();
    active.current = null;
    setView({ kind: "unavailable" });
  }, []);

  const refresh = useCallback(async () => {
    if (!live.current || active.current) return;
    const scope = captureApiPrincipalScope(tenantId, userId);
    if (!scope) { invalidate(); return; }
    const controller = new AbortController();
    active.current = controller;
    const current = () => live.current && active.current === controller &&
      !controller.signal.aborted && isCurrentApiPrincipalScope(scope);
    setView({ kind: "loading" });
    try {
      const state = await readFeedback({ conversation_id: conversationId, assistant_message_id: messageId }, scope, controller.signal);
      if (current()) setView({ kind: "ready", state });
      else if (live.current && active.current === controller) invalidate();
    } catch {
      if (live.current && active.current === controller) setView({ kind: "unavailable" });
    } finally {
      if (active.current === controller) active.current = null;
    }
  }, [conversationId, messageId, tenantId, userId, invalidate]);

  useLayoutEffect(() => {
    live.current = true;
    window.addEventListener(AUTH_INVALIDATED_EVENT, invalidate);
    window.addEventListener(AUTH_USER_UPDATED_EVENT, invalidate);
    void refresh();
    return () => {
      live.current = false;
      active.current?.abort();
      active.current = null;
      window.removeEventListener(AUTH_INVALIDATED_EVENT, invalidate);
      window.removeEventListener(AUTH_USER_UPDATED_EVENT, invalidate);
    };
  }, [refresh, invalidate]);

  async function rate(rating: FeedbackRating) {
    if (!live.current || active.current || view.kind !== "ready" ||
        view.state.revision >= Number.MAX_SAFE_INTEGER) return;
    const scope = captureApiPrincipalScope(tenantId, userId);
    if (!scope) { invalidate(); return; }
    const target = { conversation_id: conversationId, assistant_message_id: messageId };
    const requested = view.state.rating === rating ? null : rating;
    const previous = view.state.revision;
    const controller = new AbortController();
    active.current = controller;
    const current = () => live.current && active.current === controller &&
      !controller.signal.aborted && isCurrentApiPrincipalScope(scope);
    const lastVerified = view.state;
    setView({ kind: "saving", state: lastVerified });
    let committed = false;
    let conflict = false;
    try {
      await submitFeedback({ ...target, rating: requested, expected_revision: previous,
        idempotency_key: crypto.randomUUID() }, scope, controller.signal);
      committed = true;
    } catch (error) {
      if (error instanceof ApiError && [401, 403, 404].includes(error.status)) {
        if (live.current && active.current === controller) invalidate();
        return;
      }
      conflict = error instanceof ApiError && error.status === 409;
    }
    try {
      if (!current()) {
        if (live.current && active.current === controller) invalidate();
        return;
      }
      setView({ kind: "reconciling", state: lastVerified });
      const state = await readFeedback(target, scope, controller.signal);
      if (!current()) {
        if (live.current && active.current === controller) invalidate();
        return;
      }
      if (state.revision < previous || (committed && state.revision < previous + 1)) {
        setView({ kind: "unavailable" });
        return;
      }
      const confirmed = committed && state.revision === previous + 1 && state.rating === requested;
      setView({ kind: "ready", state, notice: confirmed ? "Feedback saved."
        : conflict ? "Feedback changed elsewhere. Current rating shown."
        : "Save not confirmed. Current rating shown." });
    } catch {
      if (live.current && active.current === controller) setView({ kind: "unavailable" });
    } finally {
      if (active.current === controller) active.current = null;
    }
  }

  // Do not display controls before successful backend eligibility/readback.
  if (view.kind === "unavailable") return <button type="button" onClick={() => void refresh()}
    className="min-h-9 rounded px-2 text-xs text-muted-foreground focus-visible:outline-2 focus-visible:outline-ring">Check feedback access</button>;
  if (view.kind === "loading") return <span role="status" className="text-xs text-muted-foreground">Checking feedback…</span>;
  // Keep the same native buttons mounted through a write and its readback.
  // aria-disabled preserves keyboard focus; rate() still rejects every
  // activation while a request is in flight. Display only the last verified
  // rating, never the requested (uncommitted) rating.
  if (!("state" in view)) return null;
  const busy = view.kind !== "ready";
  const disabled = busy || view.state.revision >= Number.MAX_SAFE_INTEGER;
  const notice = view.kind === "saving" ? "Saving feedback…" :
    view.kind === "reconciling" ? "Checking current feedback…" :
    view.kind === "ready" ? view.notice : undefined;
  return <div className="flex flex-wrap items-center gap-1">
    <div role="group" aria-label="Response feedback" className="flex items-center gap-1" aria-busy={busy}>
      <button type="button" aria-label="Helpful" aria-pressed={view.state.rating === "helpful"}
        aria-disabled={disabled} onClick={() => { if (!disabled) void rate("helpful"); }}
        className="inline-flex min-h-9 min-w-9 items-center justify-center rounded hover:bg-muted aria-pressed:bg-muted focus-visible:outline-2 focus-visible:outline-ring aria-disabled:opacity-50">
        <ThumbsUp aria-hidden="true" className="h-4 w-4" />
      </button>
      <button type="button" aria-label="Not helpful" aria-pressed={view.state.rating === "not_helpful"}
        aria-disabled={disabled} onClick={() => { if (!disabled) void rate("not_helpful"); }}
        className="inline-flex min-h-9 min-w-9 items-center justify-center rounded hover:bg-muted aria-pressed:bg-muted focus-visible:outline-2 focus-visible:outline-ring aria-disabled:opacity-50">
        <ThumbsDown aria-hidden="true" className="h-4 w-4" />
      </button>
    </div>
    <span role="status" aria-atomic="true" className="text-xs text-muted-foreground">{notice}</span>
  </div>;
}
