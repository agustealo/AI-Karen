import { NextRequest, NextResponse } from "next/server";
import { proxyToBackend } from "../../../../../_lib/backend-proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ conversationId: string; assistantMessageId: string }> },
): Promise<NextResponse> {
  const { conversationId, assistantMessageId } = await params;
  if (request.nextUrl.search || !uuid.test(conversationId) || !uuid.test(assistantMessageId)) {
    return NextResponse.json(
      { detail: "Invalid feedback readback target" },
      { status: 422, headers: { "cache-control": "private, no-store" } },
    );
  }
  const response = await proxyToBackend(
    request,
    `/api/chat/ag-ui/feedback/${conversationId}/${assistantMessageId}`,
    { retryAttempts: 1, followRedirects: false },
  );
  response.headers.set("cache-control", "private, no-store");
  return response;
}
