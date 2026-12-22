import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

import {
  DELETE,
  GET,
  PATCH,
  POST,
  PUT,
} from "@/app/api/settings/[[...path]]/route";

const nativeFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = nativeFetch;
  vi.restoreAllMocks();
});

function settingsRequest(method: string) {
  return new NextRequest(
    "http://localhost:3000/api/settings/model/providers/hermes/chat-access",
    method === "GET" || method === "DELETE"
      ? { method }
      : {
          method,
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ provider_enabled: true }),
        },
  );
}

describe("same-origin settings proxy methods", () => {
  it("exports every method the settings surface uses, including PATCH", () => {
    for (const handler of [GET, PUT, PATCH, POST, DELETE]) {
      expect(typeof handler).toBe("function");
    }
  });

  it("forwards a PATCH chat-access mutation to the canonical backend path", async () => {
    const fetchSpy = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchSpy);

    const response = await PATCH(settingsRequest("PATCH"));

    expect(response.status).toBe(200);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    const [target, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
    expect(target).toContain(
      "/api/settings/model/providers/hermes/chat-access",
    );
    expect(init.method).toBe("PATCH");
  });
});
