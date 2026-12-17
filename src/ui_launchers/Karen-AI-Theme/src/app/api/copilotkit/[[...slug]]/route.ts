import { HttpAgent } from "@ag-ui/client";
import { NextRequest, NextResponse } from "next/server";

import { getBackendBaseUrl } from "../../_lib/backend-proxy";
import { sanitizeBackendCookies } from "../../_lib/backend-cookies";
import { ownedThreadHistoryId, readKarenOwnedThreadMessages } from "../../copilotkit/_lib/owned-thread-history";
import { connectKarenOwnedThread, readKarenConnectThreadId } from "../../copilotkit/_lib/owned-thread-reconnect";
import { readKarenScopedStopRunId, stopKarenOwnedRun, readKarenOwnedRunStatus, ownedDraftRetryTarget, relayKarenOwnedDraftRetry } from "../../copilotkit/_lib/owned-run-stop";
import { ownedRunEventTarget, readKarenOwnedRunEvents } from "../../copilotkit/_lib/owned-run-events";
import { verifyKarenCopilotSession } from "../../copilotkit/_lib/verify-session";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/**
 * CopilotKit is an interaction gateway, not Karen's model/tool executor.
 *
 * Every request gets a fresh runtime/agent and a fresh credential projection.
 * Never put authenticated agents in a process-global registry or reuse across
 * users/tenants. The canonical backend performs the final authorization.
 */
const CONVERSATION_UUID =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const RUN_ID = /^[A-Za-z0-9_-]{1,100}$/;
const STOP_ROUTE =
  /^\/api\/copilotkit\/agent\/default\/stop\/([0-9a-f-]{36})$/i;
const RUN_STATUS_ROUTE =
  /^\/api\/copilotkit\/agent\/default\/runs\/([0-9a-f-]{36})\/([A-Za-z0-9_-]{1,100})\/status$/i;
const SUBMISSION_STATUS_ROUTE =
  /^\/api\/copilotkit\/agent\/default\/submissions\/([0-9a-f-]{36})\/([A-Za-z0-9_-]{1,100})\/status$/i;
// Must equal the FastAPI AG_UI_MAX_REQUEST_BYTES ingress contract.
// Reject an oversized SDK envelope locally, before forwarding any credentials.
const MAX_RUN_BYTES = 262144;

/** Refuse SDK endpoints without canonical thread authorization or durability. */
function validateCopilotRoute(request: NextRequest): NextResponse | null {
  const path = request.nextUrl.pathname;
  if (request.method === "GET" && path === "/api/copilotkit/info") return null;
  if (request.method === "GET" && ownedThreadHistoryId(request)) return null;
  if (request.method === "GET" && ownedRunEventTarget(request)) return null;
  const retry = ownedDraftRetryTarget(request);
  if (retry && CONVERSATION_UUID.test(retry.threadId) &&
      (request.method === "GET" || (request.method === "POST" &&
       request.headers.get("content-type")?.toLowerCase().startsWith("application/json")))) return null;
  const statusMatch = RUN_STATUS_ROUTE.exec(path) ?? SUBMISSION_STATUS_ROUTE.exec(path);
  if (request.method === "GET" && statusMatch &&
      CONVERSATION_UUID.test(statusMatch[1])) return null;
  // Exact-run stop is handled by Karen's runtime rather than SDK in-memory
  // agent state. Thread-only/missing-body stops remain denied before auth.
  const stop = STOP_ROUTE.exec(path);
  if (request.method === "POST" && stop && CONVERSATION_UUID.test(stop[1]) &&
      request.headers.get("content-type")?.toLowerCase().startsWith("application/json")) {
    return null;
  }
  if (request.method !== "POST" ||
      (path !== "/api/copilotkit/agent/default/run" &&
       path !== "/api/copilotkit/agent/default/connect")) {
    return NextResponse.json({ detail: "CopilotKit route is unavailable" }, { status: 404 });
  }
  if (!request.headers.get("content-type")?.toLowerCase().startsWith("application/json")) {
    return NextResponse.json({ detail: "Expected JSON AG-UI request" }, { status: 415 });
  }
  const length = request.headers.get("content-length");
  if (length !== null && (!/^\d+$/.test(length) || Number(length) > MAX_RUN_BYTES)) {
    return NextResponse.json({ detail: "AG-UI input is too large" }, { status: 413 });
  }
  return null;
}

/** Transport validation only. Final thread ownership belongs to ChatRuntime. */
async function validateRunEnvelope(request: NextRequest): Promise<NextResponse | { personalRequested: boolean }> {
  if (request.method !== "POST" ||
      request.nextUrl.pathname !== "/api/copilotkit/agent/default/run") return { personalRequested: false };
  let body: string;
  try {
    body = await request.clone().text();
  } catch {
    return NextResponse.json({ detail: "Unreadable AG-UI request" }, { status: 400 });
  }
  if (new TextEncoder().encode(body).length > MAX_RUN_BYTES) {
    return NextResponse.json({ detail: "AG-UI input is too large" }, { status: 413 });
  }
  let data: unknown;
  try {
    data = JSON.parse(body);
  } catch {
    return NextResponse.json({ detail: "Malformed AG-UI request" }, { status: 400 });
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    return NextResponse.json({ detail: "Invalid AG-UI envelope" }, { status: 422 });
  }
  const run = data as Record<string, unknown>;
  if (typeof run.threadId !== "string" || !CONVERSATION_UUID.test(run.threadId) ||
      typeof run.runId !== "string" || !RUN_ID.test(run.runId)) {
    return NextResponse.json({ detail: "Invalid AG-UI conversation or run identity" }, { status: 422 });
  }
  if (!Array.isArray(run.messages) || run.messages.length < 1 || run.messages.length > 50 ||
      (run.tools !== undefined && (!Array.isArray(run.tools) || run.tools.length > 0)) ||
      (run.context !== undefined && (!Array.isArray(run.context) || run.context.length > 0)) ||
      (run.state !== undefined && run.state !== null &&
        (typeof run.state !== "object" || Array.isArray(run.state) ||
          Object.keys(run.state as object).length > 0))) {
    return NextResponse.json({ detail: "Unsupported AG-UI input" }, { status: 422 });
  }
  const hints = run.forwardedProps;
  return {
    personalRequested: Boolean(hints && typeof hints === "object" && !Array.isArray(hints) &&
      (hints as Record<string, unknown>).model_connection_scope === "personal"),
  };
}

/**
 * Feature eligibility comes from the same canonical runtime flag as AG-UI
 * execution. Successful SDK discovery alone cannot prove the transport is on.
 */
async function readKarenAgUiCapabilities(
  request: NextRequest,
  backendBaseUrl: string,
  headers: Record<string, string>,
): Promise<{
  governedHistory: boolean; observedEvents: boolean; attachmentDraftSubmission?: boolean;
  personalModelSubmission: boolean;
} | NextResponse> {
  let response: Response;
  try {
    response = await fetch(`${backendBaseUrl}/api/chat/ag-ui/capabilities`, {
      method: "GET",
      headers,
      cache: "no-store",
      redirect: "manual",
      signal: request.signal,
    });
  } catch {
    return NextResponse.json({ detail: "Karen transport availability is unknown" }, { status: 503 });
  }
  if (!response.ok || !response.headers.get("content-type")?.includes("application/json")) {
    return NextResponse.json({ detail: "Karen transport availability is unknown" }, { status: 503 });
  }
  try {
    const flags: unknown = await response.json();
    if (!flags || typeof flags !== "object" || Array.isArray(flags) ||
        typeof (flags as Record<string, unknown>).enabled !== "boolean") {
      return NextResponse.json({ detail: "Invalid Karen transport capability response" }, { status: 503 });
    }
    if (!(flags as { enabled: boolean }).enabled) {
      return NextResponse.json({ detail: "Karen AG-UI transport is disabled" }, { status: 503 });
    }
    const governed = (flags as Record<string, unknown>).governed_history;
    if (governed !== undefined && typeof governed !== "boolean") {
      return NextResponse.json({ detail: "Invalid Karen transport capability response" }, { status: 503 });
    }
    const observed = (flags as Record<string, unknown>).observed_event_journal;
    if (observed !== undefined && typeof observed !== "boolean") {
      return NextResponse.json({ detail: "Invalid Karen transport capability response" }, { status: 503 });
    }
    const attached = (flags as Record<string, unknown>).attachment_draft_submission;
    if (attached !== undefined && (typeof attached !== "boolean" ||
        (attached === true && governed !== true))) {
      return NextResponse.json({ detail: "Invalid Karen transport capability response" }, { status: 503 });
    }
    const personal = (flags as Record<string, unknown>).personal_model_submission;
    if (personal !== undefined && (typeof personal !== "boolean" ||
        (personal === true && governed !== true))) {
      return NextResponse.json({ detail: "Invalid Karen transport capability response" }, { status: 503 });
    }
    return {
      personalModelSubmission: personal === true,
      governedHistory: governed === true, observedEvents: observed === true,
      ...(typeof attached === "boolean" ? { attachmentDraftSubmission: attached } : {}),
    };
  } catch {
    return NextResponse.json({ detail: "Invalid Karen transport capability response" }, { status: 503 });
  }
}

async function verifyKarenAgUiEnabled(
  request: NextRequest,
  backendBaseUrl: string,
  headers: Record<string, string>,
): Promise<NextResponse | null> {
  const result = await readKarenAgUiCapabilities(request, backendBaseUrl, headers);
  return result instanceof NextResponse ? result : null;
}

async function handle(request: NextRequest): Promise<Response> {
  const unavailable = validateCopilotRoute(request);
  if (unavailable) return unavailable;
  const envelope = await validateRunEnvelope(request);
  if (envelope instanceof NextResponse) return envelope;
  // A missing or ineligible Vercel backend must be reported before attempting
  // session verification or spawning a CopilotKit SDK agent.
  let backendBaseUrl: string;
  try {
    backendBaseUrl = getBackendBaseUrl();
  } catch {
    return NextResponse.json(
      {
        detail: "Canonical backend connection is not configured for this deployment.",
        error_code: "BACKEND_TARGET_NOT_CONFIGURED",
      },
      { status: 503, headers: { "cache-control": "no-store" } },
    );
  }
  const auth = await verifyKarenCopilotSession(request, backendBaseUrl);
  if (auth instanceof NextResponse) return auth;

  // Recovery must remain accessible even when AG-UI capability discovery or
  // rich event replay is temporarily unavailable. This is a separate,
  // authenticated, strictly read-only projection of backend-owned text.
  // Never mount it as an SDK thread or silently downgrade normal replay.
  const recoveryThreadId = request.method === "GET"
    ? ownedThreadHistoryId(request) : null;
  const viewKeys = [...request.nextUrl.searchParams.keys()];
  const continuationRequested = recoveryThreadId !== null &&
    request.nextUrl.searchParams.get("view") === "continuation" &&
    viewKeys.length === 1;
  if (recoveryThreadId && viewKeys.includes("view") && !continuationRequested) {
    const requestedView = request.nextUrl.searchParams.get("view");
    const offsetText = request.nextUrl.searchParams.get("offset");
    const transcriptOffset = offsetText === null ? 0 : Number(offsetText);
    if (requestedView !== "transcript" ||
        viewKeys.length !== (offsetText === null ? 1 : 2) ||
        new Set(viewKeys).size !== viewKeys.length ||
        (offsetText !== null && (!/^(0|[1-9][0-9]*)$/.test(offsetText) ||
          !Number.isSafeInteger(transcriptOffset) ||
          transcriptOffset % 500 !== 0 || transcriptOffset > 100000))) {
      return NextResponse.json({ detail: "Unsupported conversation view" }, {
        status: 400, headers: { "Cache-Control": "no-store" },
      });
    }
    return readKarenOwnedThreadMessages(
      request, backendBaseUrl, auth.headers, auth.principal,
      recoveryThreadId, false, true, transcriptOffset,
    );
  }

  const capabilities = await readKarenAgUiCapabilities(request, backendBaseUrl, auth.headers);
  if (capabilities instanceof NextResponse) return capabilities;
  if (envelope.personalRequested && !capabilities.personalModelSubmission) {
    // Never downgrade a personal request to an automatic/shared run.
    return NextResponse.json({ detail: "Personal model submission is unavailable" }, {
      status: 403, headers: { "Cache-Control": "no-store" },
    });
  }

  const retryTarget = ownedDraftRetryTarget(request);
  if (retryTarget && CONVERSATION_UUID.test(retryTarget.threadId)) {
    if (!capabilities.governedHistory ||
        (retryTarget.submissionId.startsWith("draft-v2-") &&
         capabilities.attachmentDraftSubmission !== true)) {
      return NextResponse.json({ detail: "Draft retry unavailable" }, { status: 404 });
    }
    return relayKarenOwnedDraftRetry(request, backendBaseUrl, auth.headers, retryTarget);
  }

  const submissionTarget = request.method === "GET"
    ? SUBMISSION_STATUS_ROUTE.exec(request.nextUrl.pathname) : null;
  const statusTarget = request.method === "GET"
    ? RUN_STATUS_ROUTE.exec(request.nextUrl.pathname) ?? submissionTarget : null;
  if (statusTarget && CONVERSATION_UUID.test(statusTarget[1])) {
    if (!capabilities.governedHistory) {
      return NextResponse.json({ detail: "Durable run status is unavailable" }, { status: 404 });
    }
    return readKarenOwnedRunStatus(
      request, backendBaseUrl, auth.headers, statusTarget[1], statusTarget[2],
      submissionTarget ? "submissions" : "runs",
    );
  }

  const requestedCursor = request.method === "GET"
    ? ownedRunEventTarget(request) : null;
  if (requestedCursor) {
    if (!capabilities.observedEvents) {
      return NextResponse.json({ detail: "Observed event journal is unavailable" }, { status: 404 });
    }
    return readKarenOwnedRunEvents(
      request, backendBaseUrl, auth.headers, auth.principal,
      requestedCursor.threadId, requestedCursor.runId,
    );
  }

  const requestedHistoryId = request.method === "GET" ? ownedThreadHistoryId(request) : null;
  if (requestedHistoryId) {
    if (continuationRequested && !capabilities.governedHistory) {
      return NextResponse.json({ detail: "Attested continuation unavailable" }, {
        status: 404, headers: { "Cache-Control": "no-store" },
      });
    }
    return readKarenOwnedThreadMessages(
      request, backendBaseUrl, auth.headers, auth.principal, requestedHistoryId,
      capabilities.governedHistory, false, 0, continuationRequested,
      capabilities.attachmentDraftSubmission,
    );
  }
  const scopedStop = request.method === "POST"
    ? STOP_ROUTE.exec(request.nextUrl.pathname) : null;
  if (scopedStop && CONVERSATION_UUID.test(scopedStop[1])) {
    const runId = await readKarenScopedStopRunId(request);
    if (typeof runId !== "string") return runId;
    return stopKarenOwnedRun(
      request, backendBaseUrl, auth.headers, scopedStop[1], runId,
    );
  }
  if (request.method === "POST" &&
      request.nextUrl.pathname === "/api/copilotkit/agent/default/connect") {
    const threadId = await readKarenConnectThreadId(request);
    if (typeof threadId !== "string") return threadId;
    return connectKarenOwnedThread(
      request, backendBaseUrl, auth.headers, auth.principal, threadId,
      capabilities.governedHistory,
    );
  }

  // This SDK agent does not own memory, model routing, policy, or tools.
  const agent = new HttpAgent({
    url: `${backendBaseUrl}/api/chat/ag-ui`,
    headers: auth.headers,
    // Redirects must not replay authenticated transcripts to another origin.
    fetch: (url, init) => fetch(url, { ...init, redirect: "manual", cache: "no-store" }),
  });

  // Local-first default. Operators may explicitly opt into SDK metadata telemetry.
  if (process.env.COPILOTKIT_TELEMETRY_DISABLED === undefined) {
    process.env.COPILOTKIT_TELEMETRY_DISABLED = "true";
  }

  // Import after the local-first policy is configured. The SDK may initialise
  // its telemetry client on module load, before a runtime instance exists.
  const { CopilotRuntime, createCopilotRuntimeHandler } =
    await import("@copilotkit/runtime/v2");

  const copilot = new CopilotRuntime({
    agents: { default: agent },
    // The only credential-bearing headers are the current request's
    // server-verified headers above. Do not forward arbitrary x-* claims.
    forwardHeaders: { allow: ["content-type"] },
  });
  const handler = createCopilotRuntimeHandler({
    runtime: copilot,
    basePath: "/api/copilotkit",
  });

  return handler(request);
}

export const GET = handle;
export const POST = handle;
export const PATCH = handle;
export const DELETE = handle;
