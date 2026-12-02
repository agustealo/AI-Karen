import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import apiClient, { isCurrentApiPrincipalScope } from "@/lib/api";
import { readFeedback, submitFeedback, readFeedbackCapability } from "./response-feedback-api";

vi.mock("@/lib/api", () => ({
  default: { readResponseFeedback: vi.fn(), readResponseFeedbackCapabilities: vi.fn(), post: vi.fn() },
  isCurrentApiPrincipalScope: vi.fn(),
}));

const target = {
  conversation_id: "44444444-4444-4444-8444-444444444444",
  assistant_message_id: "22222222-2222-5222-8222-222222222222",
};
const scope = { tenant_id: "tenant", user_id: "owner", revision: 1 };
const mutation = {
  ...target, idempotency_key: "99999999-9999-4999-8999-999999999999",
  expected_revision: 2, rating: null,
};
const receipt = { ...target, idempotency_key: mutation.idempotency_key, rating: null, revision: 3 };
const state = { ...target, schema_version: 1, rating: null, revision: 3 };
const committed = { schema_version: 1, committed: true, receipt };

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(isCurrentApiPrincipalScope).mockReturnValue(true);
});
afterEach(() => vi.restoreAllMocks());

describe("response feedback API contract", () => {
  it("returns current state and forwards the principal and abort signal", async () => {
    const signal = new AbortController().signal;
    vi.mocked(apiClient.readResponseFeedback).mockResolvedValue(state);
    expect(await readFeedback(target, scope, signal)).toEqual(state);
    expect(apiClient.readResponseFeedback).toHaveBeenCalledWith(
      target.conversation_id, target.assistant_message_id, scope, signal,
    );
  });
  it.each([
    { revision: 0, rating: "helpful" }, { revision: -1 }, { revision: "3" },
    { revision: Number.MAX_SAFE_INTEGER + 1 }, { assistant_message_id: target.conversation_id },
    { schema_version: 2 }, { rating: "unknown" }, { committed: true },
  ])("rejects malformed or foreign current state %j", async (extra) => {
    vi.mocked(apiClient.readResponseFeedback).mockResolvedValue({ ...state, ...extra });
    await expect(readFeedback(target, scope, new AbortController().signal)).rejects.toThrow("not verified");
  });
  it("returns only a request-bound historical receipt, never a current state", async () => {
    const signal = new AbortController().signal;
    vi.mocked(apiClient.post).mockResolvedValue(committed);
    expect(await submitFeedback(mutation, scope, signal)).toEqual(receipt);
    expect(apiClient.post).toHaveBeenCalledExactlyOnceWith(
      "/api/chat/ag-ui/feedback/mutations", mutation, { signal }, scope,
    );
  });
  it.each([
    { revision: 4 }, { idempotency_key: target.conversation_id },
    { rating: "helpful" }, { conversation_id: target.assistant_message_id },
    { assistant_message_id: target.conversation_id }, { tenant_id: "foreign" },
  ])("rejects a receipt that does not bind the original mutation %j", async (extra) => {
    vi.mocked(apiClient.post).mockResolvedValue({ ...committed, receipt: { ...receipt, ...extra } });
    await expect(submitFeedback(mutation, scope, new AbortController().signal)).rejects.toThrow();
    expect(apiClient.post).toHaveBeenCalledTimes(1);
  });
  it("does not invent commitment or retry a transport failure", async () => {
    vi.mocked(apiClient.post).mockRejectedValue(new Error("network failure"));
    await expect(submitFeedback(mutation, scope, new AbortController().signal)).rejects.toThrow("network failure");
    expect(apiClient.post).toHaveBeenCalledTimes(1);
  });
  it("rejects an uncommitted response", async () => {
    vi.mocked(apiClient.post).mockResolvedValue({ ...committed, committed: false });
    await expect(submitFeedback(mutation, scope, new AbortController().signal)).rejects.toThrow("unverified");
  });
  it("rejects forged mutation authority before dispatch", async () => {
    await expect(submitFeedback({ ...mutation, tenant_id: "foreign" } as typeof mutation, scope,
      new AbortController().signal)).rejects.toThrow("Invalid feedback mutation");
    expect(apiClient.post).not.toHaveBeenCalled();
  });
  it("rejects stale principal before dispatch", async () => {
    vi.mocked(isCurrentApiPrincipalScope).mockReturnValue(false);
    await expect(submitFeedback(mutation, scope, new AbortController().signal)).rejects.toThrow("scope changed");
    expect(apiClient.post).not.toHaveBeenCalled();
  });
  it("discards a late receipt when the principal changes", async () => {
    vi.mocked(apiClient.post).mockImplementation(async () => {
      vi.mocked(isCurrentApiPrincipalScope).mockReturnValue(false);
      return committed;
    });
    await expect(submitFeedback(mutation, scope, new AbortController().signal)).rejects.toThrow("scope changed");
  });
  it("discards readback after cancellation", async () => {
    const controller = new AbortController();
    vi.mocked(apiClient.readResponseFeedback).mockImplementation(async () => {
      controller.abort();
      return state;
    });
    await expect(readFeedback(target, scope, controller.signal)).rejects.toThrow("scope changed");
  });
});


describe("authenticated feedback feature discovery", () => {
  it.each([true, false])("returns strict backend eligibility %s", async enabled => {
    const signal = new AbortController().signal;
    vi.mocked(apiClient.readResponseFeedbackCapabilities).mockResolvedValue({
      schema_version: 1, mutation_enabled: enabled,
    });
    await expect(readFeedbackCapability(scope, signal)).resolves.toBe(enabled);
    expect(apiClient.readResponseFeedbackCapabilities).toHaveBeenCalledExactlyOnceWith(scope, signal);
    expect(apiClient.post).not.toHaveBeenCalled();
  });
  it.each([
    { schema_version: 2, mutation_enabled: true },
    { schema_version: 1, mutation_enabled: "true" },
    { schema_version: 1 },
    { schema_version: 1, mutation_enabled: true, permission: "admin" },
    null,
  ])("rejects invalid capability %j", async raw => {
    vi.mocked(apiClient.readResponseFeedbackCapabilities).mockResolvedValue(raw);
    await expect(readFeedbackCapability(scope, new AbortController().signal)).rejects.toThrow("not verified");
  });
  it("rejects a late capability after principal change", async () => {
    vi.mocked(apiClient.readResponseFeedbackCapabilities).mockImplementation(async () => {
      vi.mocked(isCurrentApiPrincipalScope).mockReturnValue(false);
      return { schema_version: 1, mutation_enabled: true };
    });
    await expect(readFeedbackCapability(scope, new AbortController().signal)).rejects.toThrow("scope changed");
  });
  it("rejects aborted discovery before dispatch", async () => {
    const controller = new AbortController();
    controller.abort();
    await expect(readFeedbackCapability(scope, controller.signal)).rejects.toThrow("scope changed");
    expect(apiClient.readResponseFeedbackCapabilities).not.toHaveBeenCalled();
  });
  it("propagates denied or unavailable discovery without retry", async () => {
    vi.mocked(apiClient.readResponseFeedbackCapabilities).mockRejectedValue(new Error("unavailable"));
    await expect(readFeedbackCapability(scope, new AbortController().signal)).rejects.toThrow("unavailable");
    expect(apiClient.readResponseFeedbackCapabilities).toHaveBeenCalledTimes(1);
  });
});
