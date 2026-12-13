import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setupService, type FirstAdminInput } from "@/lib/setup";

const owner: FirstAdminInput = {
  email: "owner@example.invalid",
  full_name: "Test Owner",
  password: "FixturePass!123",
  confirm_password: "FixturePass!123",
};

const createdOwner = {
  access_token: "fixture-access",
  refresh_token: "fixture-refresh",
  token_type: "bearer",
  expires_in: 3600,
  user: {
    user_id: "fixture-owner",
    tenant_id: "fixture-tenant",
    email: owner.email,
    full_name: owner.full_name,
    is_active: true,
    roles: ["admin", "user"],
    preferences: {},
  },
  permissions: [],
  message: "Created",
};

function response(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function stalledBody(signal: AbortSignal): Response {
  return {
    ok: true,
    status: 200,
    json: () => new Promise((_, reject) => {
      signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), {
        once: true,
      });
    }),
  } as Response;
}

describe("first-run setup transport and authority", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    localStorage.clear();
  });

  it.each([
    { payload: null },
    { payload: [] },
    { payload: {} },
    { payload: { first_run_required: "false", message: "Invalid" } },
    { payload: { first_run_required: false } },
  ])("rejects malformed first-run status %#", async ({ payload }) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(payload)));
    await expect(setupService.getFirstRunStatus()).rejects.toThrow("Invalid setup status response.");
  });

  it.each([true, false])("preserves an explicit backend first-run decision: %s", async (required) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response({
      first_run_required: required,
      message: "Verified",
    })));
    await expect(setupService.getFirstRunStatus()).resolves.toEqual({
      first_run_required: required,
      message: "Verified",
    });
    expect(vi.getTimerCount()).toBe(0);
  });

  it("keeps the timeout active after headers while consuming the status body", async () => {
    let signal: AbortSignal | undefined;
    vi.stubGlobal("fetch", vi.fn(async (_input, init: RequestInit) => {
      signal = init.signal!;
      return stalledBody(signal);
    }));
    const result = setupService.getFirstRunStatus();
    const assertion = expect(result).rejects.toThrow("Setup request timed out.");
    await vi.advanceTimersByTimeAsync(9_999);
    expect(signal?.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    await assertion;
    expect(signal?.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("does not declare readiness when the readiness body stalls", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input, init: RequestInit) =>
      input === "/api/health" ? stalledBody(init.signal!) : response({ status: "healthy" })));
    const result = setupService.getSystemReadiness();
    await vi.advanceTimersByTimeAsync(10_000);
    await expect(result).resolves.toMatchObject({
      api: "error", auth: "error", database: "unknown",
    });
    expect(vi.getTimerCount()).toBe(0);
  });

  it.each([
    null, [], {}, { ...createdOwner, access_token: "" },
    { ...createdOwner, refresh_token: null },
    { ...createdOwner, token_type: "invalid" },
    { ...createdOwner, expires_in: 0 },
    { ...createdOwner, expires_in: 1.5 },
    { ...createdOwner, expires_in: "3600" },
    { ...createdOwner, expires_in: Infinity },
    { ...createdOwner, user: [] },
    { ...createdOwner, user: { ...createdOwner.user, user_id: "" } },
    { ...createdOwner, user: { ...createdOwner.user, tenant_id: null } },
    { ...createdOwner, user: { ...createdOwner.user, is_active: false } },
    { ...createdOwner, user: { ...createdOwner.user, roles: ["user"] } },
    { ...createdOwner, user: { ...createdOwner.user, roles: ["admin", 1] } },
    { ...createdOwner, user: { ...createdOwner.user, preferences: [] } },
    { ...createdOwner, permissions: [null] },
    { ...createdOwner, message: "" },
  ].map(payload => ({ payload })))("rejects malformed owner creation response %# before publishing hints", async ({ payload }) => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(payload, 201))
      .mockResolvedValueOnce(response({ first_run_required: false, message: "Configured" }));
    vi.stubGlobal("fetch", fetchMock);
    await expect(setupService.createFirstAdmin(owner)).rejects.toThrow("Invalid owner creation response.");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem("access_token")).toBeNull();
    expect(localStorage.getItem("refresh_token")).toBeNull();
    expect(localStorage.getItem("user_data")).toBeNull();
    expect(localStorage.getItem("kari_session_expected")).toBeNull();
    expect(localStorage.getItem("kari_login_success_at")).toBeNull();
  });

  it("rejects an unexpected successful HTTP status without adopting a session", async () => {
    const fetchMock = vi.fn().mockResolvedValue(response(createdOwner, 200));
    vi.stubGlobal("fetch", fetchMock);
    await expect(setupService.createFirstAdmin(owner)).rejects.toThrow("Invalid owner creation response.");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem("kari_session_expected")).toBeNull();
  });

  it("does not publish client authentication hints before backend setup confirmation", async () => {
    const payload = createdOwner;
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(payload, 201))
      .mockResolvedValueOnce(response({ message: "Missing decision" }));
    vi.stubGlobal("fetch", fetchMock);
    await expect(setupService.createFirstAdmin(owner)).rejects.toThrow("Invalid setup status response.");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(localStorage.getItem("access_token")).toBeNull();
    expect(localStorage.getItem("kari_session_expected")).toBeNull();
  });

  it("publishes existing authentication hints only after explicit confirmation", async () => {
    const schedule = vi.spyOn(window, "setTimeout");
    const clear = vi.spyOn(window, "clearTimeout");
    const payload = createdOwner;
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(payload, 201))
      .mockImplementationOnce(async () => {
        expect(localStorage.getItem("kari_session_expected")).toBeNull();
        return response({ first_run_required: false, message: "Configured" });
      });
    vi.stubGlobal("fetch", fetchMock);
    await expect(setupService.createFirstAdmin(owner)).resolves.toEqual(payload);
    expect(localStorage.getItem("kari_session_expected")).toBe("true");
    expect(localStorage.getItem("access_token")).toBe("fixture-access");
    // Storage writes may schedule unrelated jsdom storage-event timers.
    // Verify both service-owned request timers were actually cleared.
    const deadlineHandles = schedule.mock.calls.flatMap((args, index) =>
      args[1] === 10_000 ? [schedule.mock.results[index].value] : [],
    );
    expect(deadlineHandles).toHaveLength(2);
    for (const handle of deadlineHandles) {
      expect(clear).toHaveBeenCalledWith(handle);
    }
  });
});
