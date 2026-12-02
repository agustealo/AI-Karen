import { NextRequest, NextResponse } from "next/server";
import { z } from "zod";
import { proxyToBackend } from "../../../../_lib/backend-proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/**
 * KUX-04B3A: ingress validation and single-shot transport only.
 * The canonical Python runtime owns authentication, flags, source admission,
 * tenant isolation, idempotency, CAS, persistence and committed receipts.
 * Never retry an uncertain POST, follow redirects or fabricate success.
 * No consumer control or mutation feature flag is enabled by this route.
 */
const uuid = z.string().regex(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
const mutation = z.object({
  conversation_id: uuid,
  assistant_message_id: uuid,
  idempotency_key: uuid,
  expected_revision: z.number().int().min(0).max(Number.MAX_SAFE_INTEGER - 1),
  rating: z.enum(["helpful", "not_helpful"]).nullable(),
}).strict();

function rejection(detail: string, status: number): NextResponse {
  return NextResponse.json({ detail }, {
    status,
    headers: { "cache-control": "private, no-store" },
  });
}

export async function POST(request: NextRequest): Promise<NextResponse> {
  if (request.nextUrl.search) {
    return rejection("Unsupported feedback mutation query", 422);
  }
  const mediaType = request.headers.get("content-type")?.split(";")[0]?.trim().toLowerCase();
  if (mediaType !== "application/json") {
    return rejection("Feedback mutation requires application/json", 415);
  }

  // Bound untrusted input at transport ingress. Backend repeats all logical
  // validation, and is the sole authority on mutation execution.
  const declaredLength = request.headers.get("content-length");
  if (declaredLength !== null && (
    !/^\d+$/.test(declaredLength) || Number(declaredLength) > 4096
  )) {
    return rejection("Feedback mutation request too large", 413);
  }

  // Never buffer an unbounded chunked body before authentication.
  // Count raw bytes as they arrive and cancel immediately at the limit.
  const reader = request.body?.getReader();
  if (!reader) {
    return rejection("Missing feedback mutation body", 400);
  }
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let raw = "";
  let receivedBytes = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      receivedBytes += value.byteLength;
      if (receivedBytes > 4096) {
        // A cancellation failure cannot turn an oversized request into a
        // second read or an attempted backend mutation.
        await reader.cancel().catch(() => undefined);
        return rejection("Feedback mutation request too large", 413);
      }
      raw += decoder.decode(value, { stream: true });
    }
    raw += decoder.decode();
  } catch {
    return rejection("Unreadable feedback mutation body", 400);
  } finally {
    reader.releaseLock();
  }

  let value: unknown;
  try {
    value = JSON.parse(raw) as unknown;
  } catch {
    return rejection("Invalid feedback mutation JSON", 400);
  }
  const parsed = mutation.safeParse(value);
  if (!parsed.success) {
    return rejection("Invalid feedback mutation request", 422);
  }

  // Pass precisely the validated logical request, never a client principal,
  // receipt, session identity, attestation, tenant, or forwarding override.
  const response = await proxyToBackend(
    request,
    "/api/chat/ag-ui/feedback/mutations",
    {
      rawBody: JSON.stringify(parsed.data),
      retryAttempts: 1,
      followRedirects: false,
    },
  );
  response.headers.set("cache-control", "private, no-store");
  return response;
}
