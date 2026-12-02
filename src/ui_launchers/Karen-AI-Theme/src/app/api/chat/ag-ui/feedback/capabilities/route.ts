import { NextRequest, NextResponse } from "next/server";
import { proxyToBackend } from "../../../../_lib/backend-proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: NextRequest): Promise<NextResponse> {
  if (request.nextUrl.search) {
    return NextResponse.json({ detail: "Invalid feedback capability query" },
      { status: 422, headers: { "cache-control": "private, no-store" } });
  }
  const response = await proxyToBackend(request, "/api/chat/ag-ui/feedback/capabilities",
    { retryAttempts: 1, followRedirects: false });
  response.headers.set("cache-control", "private, no-store");
  return response;
}
