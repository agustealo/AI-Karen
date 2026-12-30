"use client";

import React from "react";
import { Label } from "@/components/ui/label";

/** Mirrors the backend JobBindingReceiptResponse contract (pinned by test_binding_contract_parity.py). */
export type JobBindingReceipt = {
  name: string;
  source_step: number;
  field: string;
  path?: string;
  type: string;
  sha256: string;
  bytes: number;
  required: boolean;
};

/** Recorded outcome of one step of the most recent run, as persisted by JobService. */
export type JobStepResult = {
  step?: string | null;
  step_kind?: "task" | "capability" | null;
  task_definition_id?: string | null;
  capability_id?: string | null;
  success?: boolean | null;
  accepted?: boolean | null;
  runtime_task_id?: string | null;
  status?: string | null;
  response?: string | null;
  degraded?: boolean | null;
  degradation_reason?: string | null;
  actual_provider?: string | null;
  actual_model?: string | null;
  source_count?: number | null;
  citation_count?: number | null;
  sources?: Array<{ title?: string | null; url?: string | null }> | null;
  machine_verification?: {
    status: "not_configured" | "passed" | "failed";
    independently_verified: false;
    reason?: string | null;
  } | null;
  input_bindings?: JobBindingReceipt[] | null;
};

interface JobLastRunRecordProps {
  results: JobStepResult[];
  showHeading?: boolean;
  defaultOpen?: boolean;
}

/**
 * Canonical renderer for a job's persisted `last_results`, shared by Workflow Library cards
 * and the Studio Execution Drawer so degraded fallback warnings, provider/model provenance,
 * verification status, sources, and binding receipts are never omitted.
 */
export function JobLastRunRecord({
  results,
  showHeading = true,
  defaultOpen = false,
}: JobLastRunRecordProps) {
  return (
    <div className="space-y-2">
      {showHeading && <Label className="text-xs font-semibold">Last run record</Label>}
      <p className="text-xs text-muted-foreground">
        Runtime completion, schema verification and deliverable acceptance are separate outcomes.
        A completed runtime step is not an accepted deliverable, and a passed schema check does not
        verify external work.
      </p>
      {results.map((result, i) => (
        <details key={i} open={defaultOpen} className="rounded-md border p-2 text-xs">
          <summary className="cursor-pointer break-words font-medium">
            Step {i + 1}: {result.step || "task"} — {result.accepted === true
              ? "accepted"
              : result.success
                ? "completed, not accepted"
                : "unsuccessful"}
            {result.degraded && ` · degraded fallback (${result.degradation_reason || "reason not recorded"})`}
            {result.machine_verification?.status === "failed" && " · machine verification failed"}
            {result.machine_verification?.status === "passed" && " · output schema passed (external work unverified)"}
          </summary>
          <div className="mt-2 space-y-1 break-words">
            {result.status && <p>Runtime status · {result.status}</p>}
            {result.step_kind === "capability"
              ? (result.actual_provider
                  ? <p>Search provider · {result.actual_provider}</p>
                  : <p className="text-muted-foreground">Capability provider identity was not recorded for this step.</p>)
              : (result.actual_provider || result.actual_model
                  ? <p>Provider · {result.actual_provider || "not recorded"} · Model · {result.actual_model || "not recorded"}</p>
                  : <p className="text-muted-foreground">Provider and model identities were not recorded for this step.</p>)}
            {result.response
              ? <div className="space-y-1">
                <p className="font-medium">Answer returned</p>
                <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded bg-muted/30 p-2 text-xs">{result.response}</pre>
              </div>
              : <p>No natural-language answer was returned for this step.</p>}
            {!!result.sources?.length && <div className="space-y-1">
              <p className="font-medium">Sources ({result.source_count ?? result.sources.length} recorded)</p>
              <ul className="space-y-1">
                {result.sources.map((source, index) => <li key={index} className="break-all">
                  {source.title || "Untitled source"}{source.url ? ` — ${source.url}` : ""}
                </li>)}
              </ul>
              {(result.source_count ?? result.sources.length) > result.sources.length &&
                <p className="text-muted-foreground">Showing the first {result.sources.length} of {result.source_count} recorded source references.</p>}
            </div>}
            {!!result.citation_count && <p>Citations recorded · {result.citation_count}</p>}
            {!!result.input_bindings?.length && <>
              <p className="font-medium">Input binding receipts</p>
              <ul className="space-y-1">
                {result.input_bindings.map(receipt => <li key={receipt.name} className="break-words">
                  {receipt.name} ({receipt.type}{receipt.required ? "" : ", optional"}) ← step {receipt.source_step + 1} · {receipt.path ? `${receipt.field}.${receipt.path}` : receipt.field} · {receipt.bytes} bytes · sha256 {receipt.sha256.slice(0, 12)}…
                </li>)}
              </ul>
            </>}
            {result.machine_verification?.reason && <p className="text-muted-foreground">Verification · {result.machine_verification.reason}</p>}
          </div>
        </details>
      ))}
    </div>
  );
}
