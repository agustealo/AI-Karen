import { NextRequest, NextResponse } from "next/server";

const MAX_STOP_BYTES = 4096;
const RUN_ID = /^[A-Za-z0-9_-]{1,100}$/;

/**
 * Only an exact runId can be stopped. The SDK's thread-only stop behavior is
 * deliberately denied: a threadId is never a capability or a unique run.
 */
export async function readKarenScopedStopRunId(
  request: NextRequest,
): Promise<string | NextResponse> {
  const length = request.headers.get("content-length");
  if (length !== null && (!/^\d+$/.test(length) || Number(length) > MAX_STOP_BYTES)) {
    return NextResponse.json({ detail: "Stop request too large" }, { status: 413 });
  }
  let input: unknown;
  try {
    const reader = request.clone().body?.getReader();
    if (!reader) throw new Error("Missing request");
    const decoder = new TextDecoder("utf-8", { fatal: true });
    let bytes = 0;
    let body = "";
    while (true) {
      const part = await reader.read();
      if (part.done) break;
      bytes += part.value.byteLength;
      if (bytes > MAX_STOP_BYTES) {
        // A cloned NextRequest body uses a tee. Awaiting reader.cancel()
        // may wait for the original, unconsumed branch and deadlock the
        // request. Reject immediately; cancellation is best-effort only.
        void reader.cancel().catch(() => undefined);
        return NextResponse.json({ detail: "Stop request too large" }, { status: 413 });
      }
      body += decoder.decode(part.value, { stream: true });
    }
    body += decoder.decode();
    input = JSON.parse(body);
  } catch {
    return NextResponse.json({ detail: "Malformed stop request" }, { status: 400 });
  }
  if (!input || typeof input !== "object" || Array.isArray(input)) {
    return NextResponse.json({ detail: "Invalid stop request" }, { status: 422 });
  }
  const values = input as Record<string, unknown>;
  if (
    Object.keys(values).length !== 1 ||
    typeof values.runId !== "string" ||
    !RUN_ID.test(values.runId)
  ) {
    return NextResponse.json({
      detail: "A specific runId is required to cancel a run",
    }, { status: 422 });
  }
  return values.runId;
}


/** Shared bounded parser for trusted backend run receipts and read-only status.
 * Never buffer arbitrary upstream JSON, follow redirects or expose raw errors.
 */
async function readBoundedRunJson(response: Response | Request, maxBytes = MAX_STOP_BYTES): Promise<unknown> {
  const reader = response.body?.getReader();
  if (!reader) throw new Error("missing receipt");
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let bytes = 0;
  let body = "";
  while (true) {
    const part = await reader.read();
    if (part.done) break;
    bytes += part.value.byteLength;
    if (bytes > maxBytes) {
      void reader.cancel().catch(() => undefined);
      throw new RangeError("oversized receipt");
    }
    body += decoder.decode(part.value, { stream: true });
  }
  body += decoder.decode();
  return JSON.parse(body);
}

/**
 * Canonical FastAPI still enforces user, tenant, thread ownership and RLS.
 * The SDK runner is NOT invoked; it has no Karen chat cancellation authority.
 */
export async function stopKarenOwnedRun(
  request: NextRequest,
  backendBaseUrl: string,
  verifiedHeaders: Record<string, string>,
  threadId: string,
  runId: string,
): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(
      backendBaseUrl + "/api/chat/ag-ui/runs/" + threadId + "/" + runId + "/cancel",
      {
        method: "POST",
        headers: verifiedHeaders,
        redirect: "manual",
        cache: "no-store",
        signal: request.signal,
      },
    );
  } catch {
    return NextResponse.json({ detail: "Run cancellation unavailable" }, { status: 503 });
  }
  if (response.status === 404 || response.status === 401 || response.status === 403) {
    return NextResponse.json({ detail: "Chat run unavailable" }, { status: 404 });
  }
  if (response.status === 409) {
    return NextResponse.json({ detail: "Chat run is no longer cancellable" }, { status: 409 });
  }
  if (
    (response.status !== 202 && response.status !== 200) ||
    !response.headers.get("content-type")?.includes("application/json")
  ) {
    return NextResponse.json({ detail: "Run cancellation unavailable" }, { status: 503 });
  }
  let receipt: unknown;
  try {
    receipt = await readBoundedRunJson(response);
  } catch {
    return NextResponse.json({ detail: "Invalid cancellation receipt" }, { status: 503 });
  }
  if (!receipt || typeof receipt !== "object" || Array.isArray(receipt)) {
    return NextResponse.json({ detail: "Invalid cancellation receipt" }, { status: 503 });
  }
  const state = receipt as Record<string, unknown>;
  if (response.status === 202 && state.status === "cancelling" &&
      state.cancel_requested === true && state.cancellation_confirmed === false) {
    return NextResponse.json(
      { status: "cancelling", cancel_requested: true, cancellation_confirmed: false },
      { status: 202, headers: { "Cache-Control": "private, no-store" } },
    );
  }
  if (response.status === 200 && state.status === "cancelled" &&
      state.cancel_requested === true && state.cancellation_confirmed === true) {
    return NextResponse.json(
      { status: "cancelled", cancel_requested: true, cancellation_confirmed: true },
      { status: 200, headers: { "Cache-Control": "private, no-store" } },
    );
  }
  return NextResponse.json({ detail: "Invalid cancellation receipt" }, { status: 503 });
}

/**
 * Read the canonical owned run state without resending a stop mutation.
 * The server still reauthorizes tenant, user, conversation and run row.
 */
export async function readKarenOwnedRunStatus(
  request: NextRequest,
  backendBaseUrl: string,
  verifiedHeaders: Record<string, string>,
  threadId: string,
  runId: string,
  selector: "runs" | "submissions" = "runs",
): Promise<Response> {
  if (!RUN_ID.test(runId) || (selector !== "runs" && selector !== "submissions")) {
    return NextResponse.json({ detail: "Invalid run identity" }, { status: 422 });
  }
  const admissionView = selector === "submissions" && request.nextUrl.search === "?view=admission";
  const connectionView = selector === "submissions" && request.nextUrl.search === "?view=connection";
  if (request.nextUrl.search && !admissionView && !connectionView) {
    return NextResponse.json({ detail: "Unsupported run status view" }, { status: 422 });
  }
  let response: Response;
  try {
    response = await fetch(
      backendBaseUrl + "/api/chat/ag-ui/" + selector + "/" + threadId + "/" + runId + "/status" +
        (admissionView ? "?view=admission" : connectionView ? "?view=connection" : ""),
      {
        method: "GET",
        headers: verifiedHeaders,
        cache: "no-store",
        redirect: "manual",
        signal: request.signal,
      },
    );
  } catch {
    return NextResponse.json({ detail: "Chat run status unavailable" }, { status: 503 });
  }
  if ([401, 403, 404].includes(response.status)) {
    return NextResponse.json({ detail: "Chat run unavailable" }, { status: 404 });
  }
  if (response.status !== 200 ||
      !response.headers.get("content-type")?.includes("application/json")) {
    return NextResponse.json({ detail: "Chat run status unavailable" }, { status: 503 });
  }
  let data: unknown;
  try {
    data = await readBoundedRunJson(response);
  } catch {
    return NextResponse.json({ detail: "Invalid run status receipt" }, { status: 503 });
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    return NextResponse.json({ detail: "Invalid run status receipt" }, { status: 503 });
  }
  const record = data as Record<string, unknown>;
  if (connectionView) {
    const draft = /^(?:draft-v1-([1-9][0-9]{0,15})|draft-v2-([1-9][0-9]{0,15})-([a-f0-9]{64}))$/.exec(runId);
    const revision = draft ? Number(draft[1] ?? draft[2]) : NaN;
    const source = record.binding_source;
    const sourceId = record.source_submission_id;
    const selection = record.model_connection_selection;
    const check = record.connection_check;
    const previous = draft && revision > 1
      ? draft[1] ? "draft-v1-" + (revision - 1) : "draft-v2-" + (revision - 1) + "-" + draft[3]
      : null;
    const invalid = () => NextResponse.json({ detail: "Invalid connection recovery receipt" }, { status: 503 });
    if (!draft || !Number.isSafeInteger(revision) || revision > Number.MAX_SAFE_INTEGER - 1 ||
        record.submissionId !== runId ||
        !["admitted", "prepared_retry", "not_admitted"].includes(String(source)) ||
        (source === "admitted" && sourceId !== runId) ||
        (source === "prepared_retry" && (previous === null || sourceId !== previous)) ||
        (source === "not_admitted" && (sourceId !== null || selection !== null))) return invalid();
    let projected: Record<string, unknown> | null = null;
    if (selection !== null) {
      if (!selection || typeof selection !== "object" || Array.isArray(selection)) return invalid();
      const row = selection as Record<string, unknown>;
      if (Object.keys(row).length !== 4 ||
          typeof row.provider !== "string" || !/^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,99}$/.test(row.provider) ||
          typeof row.model !== "string" || !/^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$/.test(row.model) ||
          row.provider.toLowerCase() === "auto" || row.model.toLowerCase() === "auto" ||
          (row.scope !== "personal" && row.scope !== "shared") ||
          (row.scope === "shared" && row.credential_id !== null) ||
          (row.scope === "personal" && (!draft[1] || typeof row.credential_id !== "string" ||
            !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(row.credential_id) ||
            row.credential_id === "00000000-0000-0000-0000-000000000000"))) return invalid();
      projected = { scope: row.scope, provider: row.provider, model: row.model, credential_id: row.credential_id };
    }
    if (projected?.scope === "personal" ? check !== "current_consent" && check !== "unavailable"
        : check !== "not_applicable") return invalid();
    return NextResponse.json({
      submissionId: runId, binding_source: source, source_submission_id: sourceId,
      model_connection_selection: projected, connection_check: check,
    }, { headers: { "Cache-Control": "private, no-store" } });
  }
  if (admissionView && record.status === "not_admitted" &&
      record.submissionId === runId && Object.keys(record).length === 2) {
    return NextResponse.json({ status: "not_admitted", submissionId: runId }, {
      status: 200, headers: { "Cache-Control": "private, no-store" },
    });
  }
  if (typeof record.status !== "string" ||
      !["running", "cancelling", "cancelled", "completed", "failed",
        "orphaned", "interrupted"].includes(record.status) ||
      typeof record.cancel_requested !== "boolean" ||
      typeof record.cancellation_confirmed !== "boolean" ||
      (record.cancellation_confirmed === true &&
        (record.status !== "cancelled" || record.cancel_requested !== true))) {
    return NextResponse.json({ detail: "Invalid run status receipt" }, { status: 503 });
  }
  // Submission correlation is not execution authority. Require the exact
  // requested submission and a valid original transport identity.
  if (selector === "submissions" &&
      (record.submissionId !== runId || typeof record.runId !== "string" ||
       !RUN_ID.test(record.runId))) {
    return NextResponse.json({ detail: "Invalid run status receipt" }, { status: 503 });
  }
  return NextResponse.json({
    ...(selector === "submissions" ? {
      runId: record.runId, submissionId: runId,
    } : {}),
    status: record.status,
    cancel_requested: record.cancel_requested,
    cancellation_confirmed: record.cancellation_confirmed,
  }, { status: 200, headers: { "Cache-Control": "private, no-store" } });
}


// Retry preparation is not a run, stop or SDK operation. The canonical
// ledger owns eligibility and revision advancement; this is transport only.
const DRAFT_RETRY_ROUTE = /^\/api\/copilotkit\/agent\/default\/draft-retry\/([0-9a-f-]{36})\/(draft-v1-([1-9][0-9]{0,15})|draft-v2-([1-9][0-9]{0,15})-[a-f0-9]{64})$/;
const MAX_RETRY_BYTES = 65536;
type DraftRetryTarget = { threadId: string; submissionId: string; revision: number };

export function ownedDraftRetryTarget(request: NextRequest): DraftRetryTarget | null {
  if (!["GET", "POST"].includes(request.method) || request.nextUrl.search) return null;
  const match = DRAFT_RETRY_ROUTE.exec(request.nextUrl.pathname);
  if (!match) return null;
  const revision = Number(match[3] ?? match[4]);
  if (!Number.isSafeInteger(revision) || revision >= Number.MAX_SAFE_INTEGER - 1) return null;
  return { threadId: match[1], submissionId: match[2], revision };
}

export async function relayKarenOwnedDraftRetry(
  request: NextRequest, backendBaseUrl: string, verifiedHeaders: Record<string, string>,
  target: DraftRetryTarget,
): Promise<Response> {
  const mutation = request.method === "POST";
  let body: string | undefined;
  if (mutation) {
    const length = request.headers.get("content-length");
    if (length !== null && (!/^\d+$/.test(length) || Number(length) > MAX_RETRY_BYTES)) {
      return NextResponse.json({ detail: "Draft retry request too large" }, { status: 413 });
    }
    try {
      const input = await readBoundedRunJson(request, MAX_RETRY_BYTES);
      if (!input || typeof input !== "object" || Array.isArray(input)) {
        return NextResponse.json({ detail: "Invalid draft retry request" }, { status: 422 });
      }
      const values = input as Record<string, unknown>;
      if (Object.keys(values).length !== 2 || typeof values.submitted_text !== "string" ||
          !values.submitted_text.trim() || values.submitted_text.length > 10000 ||
          !Array.isArray(values.attachment_references) || values.attachment_references.length > 12) {
        return NextResponse.json({ detail: "Invalid draft retry request" }, { status: 422 });
      }
      // Exact reference shape/digest and all eligibility are validated again
      // by the canonical backend. No client identity or authority forwarded.
      body = JSON.stringify({
        submitted_text: values.submitted_text,
        attachment_references: values.attachment_references,
      });
    } catch (error) {
      return NextResponse.json({ detail: "Invalid draft retry request" }, {
        status: error instanceof RangeError ? 413 : 400,
      });
    }
  }
  let response: Response;
  try {
    response = await fetch(
      backendBaseUrl + "/api/chat/ag-ui/draft-retry/" + target.threadId + "/" + target.submissionId,
      {
        method: mutation ? "POST" : "GET",
        headers: { ...verifiedHeaders, ...(mutation ? { "content-type": "application/json" } : {}) },
        ...(mutation ? { body } : {}),
        redirect: "manual", cache: "no-store", signal: request.signal,
      },
    );
  } catch {
    return NextResponse.json({ detail: "Draft retry unavailable" }, { status: 503 });
  }
  if ([401, 403, 404].includes(response.status)) {
    return NextResponse.json({ detail: "Draft retry unavailable" }, { status: 404 });
  }
  if (response.status === 409 && mutation) {
    return NextResponse.json({ detail: "Draft retry is no longer eligible" }, { status: 409 });
  }
  if (response.status === 422) {
    return NextResponse.json({ detail: "Invalid draft retry request" }, { status: 422 });
  }
  if (response.status !== 200 || !response.headers.get("content-type")?.includes("application/json")) {
    return NextResponse.json({ detail: "Draft retry unavailable" }, { status: 503 });
  }
  try {
    const receipt = await readBoundedRunJson(response);
    if (!receipt || typeof receipt !== "object" || Array.isArray(receipt)) throw new Error("receipt");
    const values = receipt as Record<string, unknown>;
    if (values.submission_id !== target.submissionId ||
        (mutation ? values.revision !== target.revision + 1 : typeof values.eligible !== "boolean")) {
      throw new Error("receipt");
    }
    // Old backends may omit both causal fields. Never synthesize them
    // from eligibility or a current draft revision.
    const causal = !mutation && ("prepared_revision" in values || "prepared_current" in values);
    if (causal && (
        typeof values.prepared_current !== "boolean" ||
        (values.prepared_revision !== null && values.prepared_revision !== target.revision + 1) ||
        (values.eligible === true && values.prepared_revision !== null) ||
        (values.prepared_current === true && values.prepared_revision === null))) {
      throw new Error("receipt");
    }
    return NextResponse.json({
      submission_id: target.submissionId,
      ...(mutation ? { revision: values.revision } : {
        eligible: values.eligible,
        ...(causal ? { prepared_revision: values.prepared_revision, prepared_current: values.prepared_current } : {}),
      }),
    }, { headers: { "Cache-Control": "private, no-store" } });
  } catch {
    return NextResponse.json({ detail: "Invalid draft retry receipt" }, { status: 503 });
  }
}
