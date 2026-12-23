import { NextRequest, NextResponse } from "next/server";

export type KarenVerifiedPrincipal = {
  user_id: string;
  tenant_id: string;
  is_active: boolean;
};

const MAX_HISTORY_BYTES = 2 * 1024 * 1024;
const MAX_MESSAGES = 500;
const CONVERSATION_UUID =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const HISTORY_ROUTE =
  /^\/api\/copilotkit\/threads\/([0-9a-f-]{36})\/messages$/i;

export function ownedThreadHistoryId(request: NextRequest): string | null {
  const match = HISTORY_ROUTE.exec(request.nextUrl.pathname);
  return match && CONVERSATION_UUID.test(match[1]) ? match[1] : null;
}

async function readBoundedJson(response: Response): Promise<unknown> {
  const reader = response.body?.getReader();
  if (!reader) throw new Error("Missing canonical response body");
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let length = 0;
  let content = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    length += value.byteLength;
    if (length > MAX_HISTORY_BYTES) {
      await reader.cancel().catch(() => undefined);
      throw new Error("Canonical response exceeds limit");
    }
    content += decoder.decode(value, { stream: true });
  }
  content += decoder.decode();
  return JSON.parse(content);
}

type ReplayDiagnostic = { error_code: string; correlation_id?: string };

// A provider response, error text, request parameter or saved message must
// never decide which diagnostic becomes public. Map only backend-owned,
// allow-listed projection reason codes to fixed, nonsensitive categories.
const REPLAY_PUBLIC_REASONS: Readonly<Record<string, string>> = {
  history_message_limit: "HISTORY_REPLAY_LIMIT",
  history_byte_limit: "HISTORY_REPLAY_LIMIT",
  incomplete_presentation_capture: "HISTORY_PRESENTATION_INCOMPLETE",
  invalid_persisted_presentation: "HISTORY_PRESENTATION_INVALID",
  invalid_presentation_projection: "HISTORY_PRESENTATION_INVALID",
  unsupported_rich_history: "HISTORY_RICH_UNSUPPORTED",
  invalid_canonical_message: "HISTORY_MESSAGE_INVALID",
  invalid_message_metadata: "HISTORY_MESSAGE_INVALID",
  unattested_runtime_metadata: "HISTORY_ATTESTATION_MISSING",
  modified_attested_message: "HISTORY_ATTESTATION_MISMATCH",
  unattested_observed_activity: "HISTORY_ATTESTATION_MISMATCH",
  invalid_attested_agent_activity: "HISTORY_ATTESTATION_MISMATCH",
  orphaned_observed_activity: "HISTORY_ATTESTATION_MISMATCH",
  unserializable_attested_message: "HISTORY_ATTESTATION_MISMATCH",
  unexpected_replay_event: "HISTORY_EVENT_INVALID",
  unserializable_history: "HISTORY_REPLAY_INVALID",
} as const;

function governedReplayDiagnostic(response: Response): ReplayDiagnostic | undefined {
  const reason = response.headers.get("x-karen-history-replay-reason");
  if (!reason || !Object.hasOwn(REPLAY_PUBLIC_REASONS, reason)) return undefined;
  const correlation = response.headers.get("x-correlation-id");
  return {
    error_code: REPLAY_PUBLIC_REASONS[reason],
    ...(correlation && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(correlation)
      ? { correlation_id: correlation }
      : {}),
  };
}

function failure(detail: string, status: number, diagnostic?: ReplayDiagnostic): NextResponse {
  return NextResponse.json(
    { detail, ...(diagnostic ?? {}) },
    { status, headers: { "Cache-Control": "no-store" } },
  );
}

async function readKarenGovernedHistory(
  request: NextRequest,
  baseUrl: string,
  headers: Record<string, string>,
  principal: KarenVerifiedPrincipal,
  threadId: string,
  textContinuation = false,
  attachmentDraftSubmission?: boolean,
): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(
      baseUrl + "/api/chat/ag-ui/threads/" + threadId + "/history" +
        (textContinuation ? "?view=text_continuation" : ""),
      { method: "GET", headers, redirect: "manual", cache: "no-store", signal: request.signal },
    );
  } catch {
    return failure("Governed conversation history unavailable", 503);
  }
  if ([401, 403, 404].includes(response.status)) {
    return failure("Conversation unavailable", 404);
  }
  if (response.status === 409) {
    return failure(
      "Complete governed replay is unavailable", 409,
      governedReplayDiagnostic(response),
    );
  }
  if (response.status === 502) {
    return failure(
      "Complete governed replay could not be verified", 502,
      governedReplayDiagnostic(response),
    );
  }
  if (!response.ok || !response.headers.get("content-type")?.includes("application/json")) {
    return failure("Governed conversation history unavailable", 503);
  }
  const size = response.headers.get("content-length");
  if (size !== null && (!/^\d+$/.test(size) || Number(size) > MAX_HISTORY_BYTES)) {
    return failure("Governed history exceeds limit", 502);
  }
  let body: unknown;
  try {
    body = await readBoundedJson(response);
  } catch {
    return failure("Invalid governed conversation history", 502);
  }
  if (!body || typeof body !== "object" || Array.isArray(body)) {
    return failure("Invalid governed conversation history", 502);
  }
  const data = body as Record<string, unknown>;
  if (data.schema_version !== 1 || data.threadId !== threadId ||
      data.owner_user_id !== principal.user_id ||
      data.owner_tenant_id !== principal.tenant_id) {
    return failure("Conversation unavailable", 404);
  }
  if (!Array.isArray(data.messages) || data.messages.length > MAX_MESSAGES ||
      !Array.isArray(data.replayEvents) || data.replayEvents.length > MAX_MESSAGES * 109 ||
      data.response_source !== "persisted_history" || data.replay_only !== true ||
      (textContinuation && (
        data.continuation_authorized !== true || data.text_only !== true ||
        !Number.isInteger(data.omitted_rich_message_count) ||
        (data.omitted_rich_message_count as number) < 0 ||
        (data.omitted_rich_message_count as number) > MAX_MESSAGES ||
        data.replayEvents.length !== 0 ||
        typeof data.history_window_has_older !== "boolean" ||
        data.history_window_message_limit !== 500 ||
        (data.history_window_has_older === true && data.messages.length !== 500)
      )) ||
      (!textContinuation && data.continuation_authorized === true)) {
    return failure("Invalid governed conversation history", 502);
  }
  // Governed history must carry an explicit recovery observation. Missing
  // evidence from an older backend is not proof that no run is unresolved.
  const recovery = data.recovery_run;
  let recoveryRun: { runId: string; submissionId: string | null; status: string } | null = null;
  if (recovery !== null) {
    if (!recovery || typeof recovery !== "object" || Array.isArray(recovery)) {
      return failure("Run recovery state unavailable", 503);
    }
    const run = recovery as Record<string, unknown>;
    const validId = (value: unknown): value is string =>
      typeof value === "string" && /^[A-Za-z0-9_-]{1,100}$/.test(value);
    if (!validId(run.runId) || (run.submissionId !== null && !validId(run.submissionId)) ||
        !["running", "cancelling", "interrupted", "orphaned"].includes(String(run.status)) ||
        typeof run.status !== "string") {
      return failure("Run recovery state unavailable", 503);
    }
    recoveryRun = { runId: run.runId, submissionId: run.submissionId as string | null, status: run.status };
  }
  let historyDegraded = false;
  let unattestedMessageCount = 0;
  if (data.history_degraded !== undefined || data.unattested_message_count !== undefined) {
    // KUX-03: restoration proceeds with degraded evidence; the flag and count
    // are bounded and must never be used to render withheld artifacts.
    if (data.history_degraded !== true ||
        !Number.isInteger(data.unattested_message_count) ||
        (data.unattested_message_count as number) < 1 ||
        (data.unattested_message_count as number) > MAX_MESSAGES) {
      return failure("Invalid governed conversation history", 502);
    }
    historyDegraded = true;
    unattestedMessageCount = data.unattested_message_count as number;
  }
  const allowedRoles = new Set(["user", "assistant"]);
  const messages: Array<{ id: string; role: "user" | "assistant"; content: string }> = [];
  const owners = new Map<string, string>();
  for (const item of data.messages) {
    if (!item || typeof item !== "object" || Array.isArray(item)) {
      return failure("Invalid governed message", 502);
    }
    const m = item as Record<string, unknown>;
    if (Object.keys(m).some((key) => !["id", "role", "content"].includes(key)) ||
        typeof m.id !== "string" || !m.id || m.id.length > 200 ||
        typeof m.role !== "string" || !allowedRoles.has(m.role) ||
        typeof m.content !== "string" || m.content.length > 65536 ||
        owners.has(m.id)) {
      return failure("Invalid governed message", 502);
    }
    owners.set(m.id, m.role);
    messages.push({ id: m.id, role: m.role as "user" | "assistant", content: m.content });
  }
  const replayEvents: Array<Record<string, unknown>> = [];
  for (const entry of data.replayEvents) {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
      return failure("Invalid governed replay event", 502);
    }
    const e = entry as Record<string, unknown>;
    if (Object.keys(e).some((key) => !["type", "name", "value", "messageId"].includes(key)) ||
        e.type !== "CUSTOM" ||
        !["karen.presentation.v1", "karen.execution_receipt.v1",
          "karen.response_integrity.v1", "karen.agent_step.v1",
          "karen.plugin_management_preflight.v1", "karen.verified_citations.v1",
          "karen.verified_attachment_history.v1",
          "karen.automation_receipt.v1",
          "karen.automation_proposal.v1", "karen.standalone_task_proposal.v1",
           "karen.standalone_task_save_receipt.v1"].includes(String(e.name)) ||
        typeof e.name !== "string" ||
        typeof e.messageId !== "string" || owners.get(e.messageId) !== "assistant" ||
        !e.value || typeof e.value !== "object" || Array.isArray(e.value)) {
      return failure("Invalid governed replay event", 502);
    }
    replayEvents.push({ type: "CUSTOM", name: e.name, value: e.value, messageId: e.messageId });
  }
  // Only the authenticated capability response supplied by the route is
  // authoritative for protocol support, never arbitrary history metadata.
  const attachmentCapability = typeof attachmentDraftSubmission === "boolean"
    ? { attachment_draft_submission: attachmentDraftSubmission } : {};
  return NextResponse.json(
    textContinuation
      ? {
        threadId, messages, replayEvents: [], recovery_run: recoveryRun,
        ...attachmentCapability,
        text_only: true, continuation_authorized: true,
        omitted_rich_message_count: data.omitted_rich_message_count,
        history_window_has_older: data.history_window_has_older,
        history_window_message_limit: 500,
        ...(historyDegraded
          ? { history_degraded: true, unattested_message_count: unattestedMessageCount }
          : {}),
      }
      : {
        threadId, messages, replayEvents, recovery_run: recoveryRun, ...attachmentCapability,
        ...(historyDegraded
          ? { history_degraded: true, unattested_message_count: unattestedMessageCount }
          : {}),
      },
    { headers: { "Cache-Control": "private, no-store" } },
  );
}


/**
 * Karen conversation repository remains sole owner. CopilotKit receives an
 * ephemeral, bounded projection and never touches its unauthorised thread store.
 */
export async function readKarenOwnedThreadMessages(
  request: NextRequest,
  baseUrl: string,
  headers: Record<string, string>,
  principal: KarenVerifiedPrincipal,
  threadId: string,
  governedHistory = false,
  readOnlyTranscript = false,
  transcriptOffset = 0,
  textContinuation = false,
  attachmentDraftSubmission?: boolean,
): Promise<Response> {
  if (textContinuation && !governedHistory) {
    return failure("Attested text continuation unavailable", 404);
  }
  if (governedHistory && !readOnlyTranscript) {
    return readKarenGovernedHistory(
      request, baseUrl, headers, principal, threadId, textContinuation, attachmentDraftSubmission,
    );
  }
  let response: Response;
  try {
    response = await fetch(baseUrl + "/api/conversations/" + threadId + "?message_limit=" +
      (MAX_MESSAGES + 1) +
      (readOnlyTranscript && transcriptOffset > 0 ? "&message_offset=" + transcriptOffset : ""), {
      method: "GET",
      headers,
      redirect: "manual",
      cache: "no-store",
      signal: request.signal,
    });
  } catch {
    return failure("Conversation history unavailable", 503);
  }

  // Do not reveal to a foreign principal whether the thread exists.
  if ([401, 403, 404].includes(response.status)) {
    return failure("Conversation unavailable", 404);
  }
  if (!response.ok || !response.headers.get("content-type")?.includes("application/json")) {
    return failure("Conversation history unavailable", 503);
  }
  const length = response.headers.get("content-length");
  if (length !== null && (!/^\d+$/.test(length) || Number(length) > MAX_HISTORY_BYTES)) {
    return failure("Conversation history exceeds limit", 502);
  }
  let snapshot: unknown;
  try {
    snapshot = await readBoundedJson(response);
  } catch {
    return failure("Invalid canonical conversation history", 502);
  }
  if (!snapshot || typeof snapshot !== "object" || Array.isArray(snapshot)) {
    return failure("Invalid canonical conversation history", 502);
  }
  const data = snapshot as Record<string, unknown>;
  // Backend GetOwnedSnapshot is the tenant boundary. Check the returned user
  // and UUID again so a faulty proxy response cannot expose another transcript.
  if (data.id !== threadId || data.user_id !== principal.user_id) {
    return failure("Conversation unavailable", 404);
  }
  if (!Array.isArray(data.messages) ||
      data.messages.length > (readOnlyTranscript ? MAX_MESSAGES + 1 : MAX_MESSAGES)) {
    return failure("Conversation history verification failed", 502);
  }
  // A bounded read-only viewing projection, never a partial SDK replay.
  // Parent updated_at is only a best-effort change hint, not an immutable
  // history revision or authorization token; each page is reauthorized.
  const revision = data.updated_at;
  if (readOnlyTranscript &&
      (typeof revision !== "string" || revision.length < 1 || revision.length > 100)) {
    return failure("Conversation revision unavailable", 502);
  }
  const hasMore = readOnlyTranscript && data.messages.length > MAX_MESSAGES;
  const page = readOnlyTranscript ? data.messages.slice(0, MAX_MESSAGES) : data.messages;

  const messages: Array<{ id: string; role: "user" | "assistant"; content: string }> = [];
  const seenIds = new Set<string>();
  let omittedEntries = 0;
  for (const item of page) {
    if (!item || typeof item !== "object" || Array.isArray(item)) {
      return failure("Invalid canonical conversation message", 502);
    }
    const message = item as Record<string, unknown>;
    // Recover only the authenticated text transcript. Tool/system messages
    // never cross this view's response boundary. Count omissions so the UI
    // cannot mistake the read-only transcript for a full rich replay.
    if (readOnlyTranscript && ["tool", "system", "developer", "function"].includes(
      String(message.role),
    )) {
      omittedEntries += 1;
      continue;
    }
    // Never silently discard privileged activity, attachments, or validated
    // presentation receipts. CopilotKit's text-only adapter cannot replay them
    // faithfully yet, so an incomplete transcript must not look restored.
    const metadata = message.metadata;
    const metadataMap =
      metadata && typeof metadata === "object" && !Array.isArray(metadata)
        ? metadata as Record<string, unknown>
        : {};
    const richKeys = [
      "structured_content", "presentation", "presentation_payload",
      "karen.presentation.v1", "tool_activity", "tool_calls",
      "attachments", "artifacts", "execution_receipt",
      "actual_provider", "actual_model", "response_source",
      "requested_provider", "requested_model", "runtime_engine",
      "fallback_level", "degradation_reason", "degraded_mode",
      "citations", "sources", "agent_steps", "tool_results",
    ];
    const carriesRichValue = (value: unknown): boolean =>
      value !== undefined && value !== null && value !== "" &&
      (!Array.isArray(value) || value.length > 0) &&
      (typeof value !== "object" || Object.keys(value).length > 0);
    if (message.role !== "user" && message.role !== "assistant") {
      return readOnlyTranscript
        ? failure("Invalid canonical conversation message", 502)
        : failure("Complete conversation replay is not yet supported", 409);
    }
    if (!readOnlyTranscript && (
      richKeys.some((key) =>
        carriesRichValue(message[key]) || carriesRichValue(metadataMap[key]),
      ) ||
      carriesRichValue(message.function_call) ||
      carriesRichValue(message.function_response)
    )) {
      return failure("Complete conversation replay is not yet supported", 409);
    }
    if (typeof message.id !== "string" || !message.id.trim() || message.id.length > 200 ||
        seenIds.has(message.id) ||
        typeof message.content !== "string" || message.content.length > 65536) {
      return failure("Invalid canonical conversation message", 502);
    }
    seenIds.add(message.id);
    messages.push({
      id: message.id, role: message.role, content: message.content,
    });
  }
  return NextResponse.json(
    readOnlyTranscript
      ? {
        threadId, messages, read_only: true, text_only: true,
        omitted_entries: omittedEntries,
        conversation_updated_at: revision,
        page_offset: transcriptOffset,
        has_more: hasMore,
        next_offset: hasMore ? transcriptOffset + MAX_MESSAGES : null,
      }
      : { threadId, messages },
    { headers: { "Cache-Control": "private, no-store" } },
  );
}
