import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { POST } from "@/app/api/chat/ag-ui/feedback/mutations/route";
import { GET as getCapability } from "@/app/api/chat/ag-ui/feedback/capabilities/route";
import { GET } from "@/app/api/chat/ag-ui/feedback/[conversationId]/[assistantMessageId]/route";

const conversationId = "44444444-4444-4444-8444-444444444444";
const assistantMessageId = "22222222-2222-5222-8222-222222222222";
const idempotencyKey = "99999999-9999-4999-8999-999999999999";
const base = "/api/chat/ag-ui/feedback";
const body = {
  conversation_id: conversationId,
  assistant_message_id: assistantMessageId,
  idempotency_key: idempotencyKey,
  expected_revision: 0,
  rating: "helpful",
};
const headers = {
  "content-type": "application/json",
  authorization: "Bearer signed-session",
  cookie: "kari_session=opaque-session; _vercel_jwt=frontend-secret",
};

function mutation(value: unknown = body, suffix = "") {
  return new NextRequest("http://localhost:3000" + base + "/mutations" + suffix, {
    method: "POST", headers, body: JSON.stringify(value),
  });
}
function readback(suffix = "", message = assistantMessageId) {
  return GET(new NextRequest("http://localhost:3000" + base + "/" + conversationId + "/" + message + suffix,
    { headers }), { params: Promise.resolve({ conversationId, assistantMessageId: message }) });
}
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe("authenticated feedback transport", () => {
  it.each(["helpful", "not_helpful", null])("forwards a valid %s mutation exactly once", async (rating) => {
    const value = { ...body, rating };
    const receipt = { schema_version: 1, committed: true, receipt: { ...value, revision: 1 } };
    const spy = vi.fn().mockResolvedValue(new Response(JSON.stringify(receipt), {
      status: 200, headers: { "content-type": "application/json", "x-correlation-id": "proof" },
    }));
    vi.stubGlobal("fetch", spy);
    const result = await POST(mutation(value));
    expect(result.status).toBe(200);
    expect(await result.json()).toEqual(receipt);
    expect(result.headers.get("cache-control")).toBe("private, no-store");
    expect(result.headers.get("x-correlation-id")).toBe("proof");
    expect(spy).toHaveBeenCalledTimes(1);
    const [url, init] = spy.mock.calls[0] as [string, RequestInit];
    expect(new URL(url).pathname).toBe(base + "/mutations");
    expect(init.method).toBe("POST");
    expect(init.redirect).toBe("manual");
    expect(init.cache).toBe("no-store");
    expect(JSON.parse(init.body as string)).toEqual(value);
    expect(new Headers(init.headers).get("authorization")).toBe(headers.authorization);
    expect(new Headers(init.headers).get("cookie")).toContain("kari_session=opaque-session");
    expect(new Headers(init.headers).get("cookie")).not.toContain("_vercel_jwt");
  });

  it.each([401, 403, 404, 409, 422, 503])("preserves backend %i without retry", async (status) => {
    const spy = vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "Rejected" }), {
      status, headers: { "content-type": "application/json" },
    }));
    vi.stubGlobal("fetch", spy);
    const result = await POST(mutation());
    expect(result.status).toBe(status);
    expect(await result.json()).toEqual({ detail: "Rejected" });
    expect(result.headers.get("cache-control")).toBe("private, no-store");
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it.each([
    { tenant_id: conversationId }, { user_id: conversationId }, { committed: true },
    { expected_revision: true }, { expected_revision: "0" },
    { expected_revision: Number.MAX_SAFE_INTEGER }, { expected_revision: -1 },
    { rating: "unknown" }, { rating: undefined },
    { conversation_id: "invalid" }, { assistant_message_id: "../auth" },
  ])("rejects invalid or authority-bearing payload %j", async (extra) => {
    const spy = vi.fn();
    vi.stubGlobal("fetch", spy);
    expect((await POST(mutation({ ...body, ...extra }))).status).toBe(422);
    expect(spy).not.toHaveBeenCalled();
  });

  it("rejects oversized, malformed and query-bearing requests", async () => {
    const spy = vi.fn();
    vi.stubGlobal("fetch", spy);
    expect((await POST(mutation({ ...body, padding: "x".repeat(5000) }))).status).toBe(413);
    expect((await POST(mutation(body, "?tenant_id=forged"))).status).toBe(422);
    const broken = new NextRequest("http://localhost:3000" + base + "/mutations", {
      method: "POST", headers, body: "{broken",
    });
    expect((await POST(broken)).status).toBe(400);
    expect(spy).not.toHaveBeenCalled();
  });

  it("does not retry an uncertain mutation or follow an upstream redirect", async () => {
    const spy = vi.fn().mockRejectedValueOnce(new Error("ECONNRESET")).mockResolvedValueOnce(
      new Response(null, { status: 307, headers: { location: "https://untrusted.example/" } }),
    );
    vi.stubGlobal("fetch", spy);
    expect((await POST(mutation())).status).toBe(502);
    expect(spy).toHaveBeenCalledTimes(1);
    expect((await POST(mutation())).status).toBe(502);
    expect(spy).toHaveBeenCalledTimes(2);
  });

  it("returns current state, including a cleared rating, without fabricating a receipt", async () => {
    const state = { schema_version: 1, conversation_id: conversationId,
      assistant_message_id: assistantMessageId, rating: null, revision: 3 };
    const spy = vi.fn().mockResolvedValue(new Response(JSON.stringify(state), {
      status: 200, headers: { "content-type": "application/json" },
    }));
    vi.stubGlobal("fetch", spy);
    const result = await readback();
    expect(result.status).toBe(200);
    expect(await result.json()).toEqual(state);
    expect(result.headers.get("cache-control")).toBe("private, no-store");
    expect(spy).toHaveBeenCalledTimes(1);
    const [url, init] = spy.mock.calls[0] as [string, RequestInit];
    expect(new URL(url).pathname).toBe(base + "/" + conversationId + "/" + assistantMessageId);
    expect(init.method).toBe("GET");
    expect(init.redirect).toBe("manual");
    expect(new Headers(init.headers).get("authorization")).toBe(headers.authorization);
  });

  it("rejects readback target and query injection before forwarding", async () => {
    const spy = vi.fn();
    vi.stubGlobal("fetch", spy);
    expect((await readback("?user_id=forged")).status).toBe(422);
    expect((await readback("", "invalid")).status).toBe(422);
    expect(spy).not.toHaveBeenCalled();
  });
});


describe("authenticated feedback capability transport", () => {
  const capabilityRequest = (suffix = "") =>
    new NextRequest("http://localhost:3000" + base + "/capabilities" + suffix, { headers });

  it.each([true, false])("forwards backend feature eligibility %s without granting authority", async enabled => {
    const payload = { schema_version: 1, mutation_enabled: enabled };
    const spy = vi.fn().mockResolvedValue(new Response(JSON.stringify(payload), {
      status: 200, headers: { "content-type": "application/json", "x-correlation-id": "capability-proof" },
    }));
    vi.stubGlobal("fetch", spy);
    const result = await getCapability(capabilityRequest());
    expect(result.status).toBe(200);
    expect(await result.json()).toEqual(payload);
    expect(result.headers.get("cache-control")).toBe("private, no-store");
    expect(result.headers.get("x-correlation-id")).toBe("capability-proof");
    expect(spy).toHaveBeenCalledTimes(1);
    const [url, init] = spy.mock.calls[0] as [string, RequestInit];
    expect(new URL(url).pathname).toBe(base + "/capabilities");
    expect(init.method).toBe("GET");
    expect(init.redirect).toBe("manual");
    expect(init.cache).toBe("no-store");
    expect(new Headers(init.headers).get("authorization")).toBe(headers.authorization);
    expect(new Headers(init.headers).get("cookie")).toContain("kari_session=opaque-session");
    expect(new Headers(init.headers).get("cookie")).not.toContain("_vercel_jwt");
  });

  it.each([401, 403, 404, 503])("preserves backend denial or unavailability %i without replay", async status => {
    const spy = vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "Rejected" }), {
      status, headers: { "content-type": "application/json" },
    }));
    vi.stubGlobal("fetch", spy);
    const result = await getCapability(capabilityRequest());
    expect(result.status).toBe(status);
    expect(await result.json()).toEqual({ detail: "Rejected" });
    expect(result.headers.get("cache-control")).toBe("private, no-store");
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it.each(["?tenant_id=foreign", "?user_id=foreign", "?mutation_enabled=true"])(
    "rejects capability query injection %s before dispatch", async suffix => {
      const spy = vi.fn();
      vi.stubGlobal("fetch", spy);
      const result = await getCapability(capabilityRequest(suffix));
      expect(result.status).toBe(422);
      expect(result.headers.get("cache-control")).toBe("private, no-store");
      expect(spy).not.toHaveBeenCalled();
    },
  );

  it("does not retry transport failure or follow upstream redirects", async () => {
    const spy = vi.fn().mockRejectedValueOnce(new Error("ECONNRESET")).mockResolvedValueOnce(
      new Response(null, { status: 307, headers: { location: "https://untrusted.example/" } }),
    );
    vi.stubGlobal("fetch", spy);
    expect((await getCapability(capabilityRequest())).status).toBe(502);
    expect(spy).toHaveBeenCalledTimes(1);
    expect((await getCapability(capabilityRequest())).status).toBe(502);
    expect(spy).toHaveBeenCalledTimes(2);
  });
});
