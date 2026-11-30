"use client";

/**
 * Interactive stopwatch presentation backed by the canonical time-query plugin.
 * Reuses StopwatchPanel and TimeQueryApi so inline chat cards and pinned side
 * panels share the exact same backend stopwatch state without resetting.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Pin, PinOff } from "lucide-react";
import { usePluginExtension } from "@/lib/extensions/hooks/usePluginExtension";
import { StopwatchPanel } from "@/plugin_repo/time-query/components/StopwatchPanel";
import { TimeQueryApi } from "@/plugin_repo/time-query/services/timeQueryApi";
import type { StopwatchState } from "@/plugin_repo/time-query/types";

export interface StopwatchPresentationData {
  id?: string;
  name?: string;
  running: boolean;
  paused: boolean;
  elapsed_ms: number;
  last_updated_at?: string | null;
  pin_requested?: boolean;
}

const STOPWATCH_SYNC_EVENT = "karen:stopwatch-sync";
export const STOPWATCH_PIN_EVENT = "karen:stopwatch-pin";

function toStopwatchState(data: StopwatchPresentationData): StopwatchState {
  return {
    stopwatch_id: data.id || "default",
    running: Boolean(data.running),
    paused: Boolean(data.paused),
    elapsed_ms: Number(data.elapsed_ms || 0),
    created_at: data.last_updated_at ?? "",
    started_at: data.running ? (data.last_updated_at ?? null) : null,
    last_updated_at: data.last_updated_at ?? null,
  };
}

export function KarenStopwatchPresentation({
  data,
  pinnedView = false,
  onUnpin,
}: {
  data: StopwatchPresentationData;
  pinnedView?: boolean;
  onUnpin?: () => void;
}) {
  const { api } = usePluginExtension("time-query");
  const timeApi = useMemo(() => new TimeQueryApi(api), [api]);
  const [state, setState] = useState<StopwatchState>(() => toStopwatchState(data));
  const [isPinned, setIsPinned] = useState<boolean>(Boolean(data.pin_requested) || pinnedView);
  const [error, setError] = useState<string | null>(null);

  // Sync live state from backend on mount so restored/pinned views show live elapsed time.
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const res = await timeApi.setStopwatchAction("status");
        if (!cancelled && res && res.status === "success" && res.stopwatch) {
          setState(res.stopwatch as StopwatchState);
        }
      } catch {
        // Keep initial presentation snapshot if plugin status check is rate-limited.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [timeApi]);

  // Auto-pin when requested by the user's turn (e.g. "pinned to the side").
  useEffect(() => {
    if (!pinnedView && data.pin_requested && typeof window !== "undefined") {
      window.dispatchEvent(
        new CustomEvent(STOPWATCH_PIN_EVENT, {
          detail: { pinned: true, state: toStopwatchState(data) },
        }),
      );
      setIsPinned(true);
    }
  }, [data, pinnedView]);

  // Synchronize stopwatch state across inline chat cards and the pinned side dock.
  useEffect(() => {
    if (typeof window === "undefined") return;
    const handleSync = (event: Event) => {
      const detail = (event as CustomEvent<StopwatchState>).detail;
      if (detail && typeof detail === "object") {
        setState(detail);
      }
    };
    const handlePin = (event: Event) => {
      const detail = (event as CustomEvent<{ pinned: boolean; state?: StopwatchState }>).detail;
      if (detail && typeof detail.pinned === "boolean") {
        setIsPinned(detail.pinned);
        if (detail.state) {
          setState(detail.state);
        }
      }
    };
    window.addEventListener(STOPWATCH_SYNC_EVENT, handleSync);
    window.addEventListener(STOPWATCH_PIN_EVENT, handlePin);
    return () => {
      window.removeEventListener(STOPWATCH_SYNC_EVENT, handleSync);
      window.removeEventListener(STOPWATCH_PIN_EVENT, handlePin);
    };
  }, []);

  const handleAction = useCallback(
    async (action: string) => {
      setError(null);
      try {
        const res = await timeApi.setStopwatchAction(action);
        if (res && res.status === "success" && res.stopwatch) {
          const next = res.stopwatch as StopwatchState;
          setState(next);
          if (typeof window !== "undefined") {
            window.dispatchEvent(new CustomEvent(STOPWATCH_SYNC_EVENT, { detail: next }));
          }
        }
      } catch {
        setError("Could not update stopwatch state. Please try again.");
      }
    },
    [timeApi],
  );

  const togglePin = useCallback(() => {
    const nextPinned = !isPinned;
    setIsPinned(nextPinned);
    if (typeof window !== "undefined") {
      window.dispatchEvent(
        new CustomEvent(STOPWATCH_PIN_EVENT, {
          detail: { pinned: nextPinned, state },
        }),
      );
    }
    if (!nextPinned && onUnpin) {
      onUnpin();
    }
  }, [isPinned, onUnpin, state]);

  return (
    <section
      aria-label={pinnedView ? "Pinned stopwatch" : "Interactive stopwatch"}
      data-testid={pinnedView ? "karen-pinned-stopwatch" : "karen-stopwatch-presentation"}
      className="my-3 min-w-0 rounded-xl border border-border/70 bg-card/80 p-3"
    >
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="text-xs font-medium text-muted-foreground">
          Time Query · {data.name || "Stopwatch"}
        </span>
        <button
          type="button"
          onClick={togglePin}
          data-testid={pinnedView ? "karen-stopwatch-unpin-button" : "karen-stopwatch-pin-button"}
          className="inline-flex items-center gap-1 rounded-md border border-border px-2 py-1 text-xs text-muted-foreground hover:bg-accent hover:text-accent-foreground"
        >
          {pinnedView || isPinned ? (
            <>
              <PinOff aria-hidden="true" className="h-3 w-3" />
              Unpin
            </>
          ) : (
            <>
              <Pin aria-hidden="true" className="h-3 w-3" />
              Pin to side
            </>
          )}
        </button>
      </div>
      <StopwatchPanel state={state} onAction={(action) => void handleAction(action)} />
      {error && (
        <p role="alert" className="mt-2 text-xs text-destructive">
          {error}
        </p>
      )}
    </section>
  );
}
