"use client";

import { Info } from "lucide-react";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

/** Canonical read-only execution and integrity receipt renderers, shared by chat surfaces. */
export function KarenResponseIntegrity({ data }: { data: unknown }) {
  if (!data || typeof data !== "object") return null;
  const receipt = data as Record<string, unknown>;
  const truncated = receipt.output_truncated === true;
  const recall = receipt.cortex_intent === "memory.recall" &&
    typeof receipt.personal_recall_grounded === "boolean";
  if (!truncated && !recall) return null;
  return (
    <section data-testid="karen-response-integrity" role="status" aria-live="polite"
      className="my-2 rounded-xl border border-border/60 px-3 py-2 text-xs">
      {truncated && <p data-testid="karen-output-truncated">
        This answer stopped at the model&apos;s output-token limit. It may be incomplete.
      </p>}
      {recall && <p data-testid="karen-recall-provenance">
        {receipt.personal_recall_grounded === true
          ? "Personal recall grounded in authorized evidence."
          : "Personal recall was not verified against authorized evidence."}
      </p>}
    </section>
  );
}

export function KarenExecutionNotice({ data }: { data: unknown }) {
  if (!data || typeof data !== "object") return null;
  const receipt = data as Record<string, unknown>;
  const fallback = typeof receipt.fallback_level === "number" && receipt.fallback_level > 0;
  const degraded = receipt.degraded_mode === true ||
    (typeof receipt.degradation_reason === "string" && Boolean(receipt.degradation_reason.trim()));
  if (!fallback && !degraded) return null;
  return (
    <p role="status" data-testid="karen-execution-notice" className="mt-2 flex items-start gap-2 text-xs text-foreground">
      <Info className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span>{fallback && degraded ? "Fallback and degraded execution reported." : fallback
        ? "A fallback was used for this response." : "Degraded execution reported."} Open response details for the saved record.</span>
    </p>
  );
}

export function KarenRestoredExecutionReceipt({ data, compact = false }: { data: unknown; compact?: boolean }) {
  if (!data || typeof data !== "object") return null;
  const receipt = data as Record<string, unknown>;
  if (
    typeof receipt.actual_provider !== "string" || !receipt.actual_provider ||
    typeof receipt.actual_model !== "string" || !receipt.actual_model ||
    typeof receipt.response_source !== "string" || !receipt.response_source
  ) return null;
  const fields = (
    <div className="min-w-0 space-y-1 break-words text-xs">
      {(typeof receipt.requested_provider === "string" || typeof receipt.requested_model === "string") && (
        <p className="mt-2">Requested: {String(receipt.requested_provider || "Unspecified")} · {String(receipt.requested_model || "Unspecified")}</p>
      )}
      <p className="mt-2">Executed provider: {receipt.actual_provider}</p>
      <p>Model: {receipt.actual_model}</p>
      <p>Response source: {receipt.response_source}</p>
      {typeof receipt.runtime_engine === "string" && receipt.runtime_engine &&
        <p>Engine: {receipt.runtime_engine}</p>}
      {typeof receipt.fallback_level === "number" && receipt.fallback_level > 0 &&
        <p>Fallback level: {receipt.fallback_level}</p>}
      {typeof receipt.degradation_reason === "string" && receipt.degradation_reason &&
        <p>Degradation reason: {receipt.degradation_reason.replace(/_/g, " ")}</p>}
      {receipt.degraded_mode === true && <p>Degraded execution reported</p>}
    </div>
  );
  if (compact) return (
    <div data-testid="karen-restored-execution-receipt">
      <Popover>
        <PopoverTrigger asChild>
          <button type="button" aria-label="Response details" title="Response details"
            className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring motion-reduce:transition-none sm:h-9 sm:w-9">
            <Info className="h-[18px] w-[18px]" aria-hidden="true" />
          </button>
        </PopoverTrigger>
        <PopoverContent align="start" aria-label="Response details"
          className="max-h-[var(--radix-popover-content-available-height)] w-80 max-w-[calc(100vw-2rem)] overflow-auto motion-reduce:animate-none">
          <h3 className="mb-1 text-sm font-semibold">Response details</h3>
          <p className="mb-3 text-xs text-muted-foreground">Saved execution record</p>
          {fields}
        </PopoverContent>
      </Popover>
    </div>
  );
  // Keep evidence reachable even when CopilotKit omits its text toolbar.
  return (
    <details data-testid="karen-restored-execution-receipt" className="my-2 text-xs">
      <summary className="cursor-pointer font-medium text-muted-foreground">Response details</summary>
      {fields}
    </details>
  );
}

