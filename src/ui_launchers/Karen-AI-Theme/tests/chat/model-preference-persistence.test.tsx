import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));

vi.mock("@/lib/api", () => ({
  apiClient: { get: api.get, put: api.put },
  isCurrentApiPrincipalScope: (scope: { tenant_id: string; user_id: string; revision: number }) =>
    scope.tenant_id === "tenant-a" && scope.user_id === "user-a" && scope.revision === 2,
}));

const { usePersistentModelRequest } = await import(
  "@/components/chat/usePersistentModelRequest"
);

const principal = { tenant_id: "tenant-a", user_id: "user-a", revision: 2 };
const pair = { provider: "hermes_proxy", model: "deepseek/deepseek-v4.1-flash" };

const savedReceipt = (revision: number, selection: typeof pair | null) => ({
  role: "conversation",
  revision,
  runtime_authorized: false,
  state: selection ? "saved" : "automatic",
  model_selection: selection ?? { provider: null, model: null },
});

describe("persistent model preference", () => {
  beforeEach(() => {
    vi.resetAllMocks();
  });

  it("loads the saved account preference instead of starting from Automatic", async () => {
    api.get.mockResolvedValueOnce(savedReceipt(4, pair));

    const { result } = renderHook(() =>
      usePersistentModelRequest({ principal, conversationId: "conversation-a" }),
    );

    await waitFor(() => expect(result.current.request).toEqual(pair));
    expect(api.put).not.toHaveBeenCalled();
  });

  it("persists a chosen provider/model and keeps it across new conversations", async () => {
    api.get
      .mockResolvedValueOnce(savedReceipt(2, null))
      .mockResolvedValueOnce(savedReceipt(2, null));
    api.put.mockResolvedValueOnce({ status: "success", ...savedReceipt(3, pair) });

    const { result, rerender } = renderHook(
      ({ conversationId }) =>
        usePersistentModelRequest({ principal, conversationId }),
      { initialProps: { conversationId: "conversation-a" } },
    );
    await waitFor(() => expect(result.current.request).toBeNull());

    act(() => result.current.selectModelRequest(pair));
    await waitFor(() => expect(result.current.request).toEqual(pair));
    await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
    expect(api.put).toHaveBeenCalledWith(
      "/api/settings/model-selection",
      { provider: pair.provider, model: pair.model, expected_revision: 2 },
      {},
      principal,
    );

    rerender({ conversationId: "conversation-b" });
    await waitFor(() =>
      expect(result.current.request).toEqual(pair),
    );
  });

  it("clears the saved preference when Automatic is chosen", async () => {
    api.get.mockResolvedValueOnce(savedReceipt(5, pair));
    const { result } = renderHook(() =>
      usePersistentModelRequest({ principal, conversationId: "conversation-a" }),
    );
    await waitFor(() => expect(result.current.request).toEqual(pair));

    api.get.mockResolvedValueOnce(savedReceipt(5, pair));
    api.put.mockResolvedValueOnce({
      status: "success",
      ...savedReceipt(6, null),
    });

    act(() => result.current.selectModelRequest(null));
    await waitFor(() => expect(result.current.request).toBeNull());
    await waitFor(() =>
      expect(api.put).toHaveBeenCalledWith(
        "/api/settings/model-selection",
        { provider: null, model: null, expected_revision: 5 },
        {},
        principal,
      ),
    );
  });

  it("never persists a personal connection choice", async () => {
    api.get.mockResolvedValueOnce(savedReceipt(2, null));
    const { result } = renderHook(() =>
      usePersistentModelRequest({ principal, conversationId: "conversation-a" }),
    );
    await waitFor(() => expect(result.current.request).toBeNull());

    act(() =>
      result.current.selectModelRequest({
        provider: "openai",
        model: "private-model",
        credentialId: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
      }),
    );

    expect(result.current.request?.credentialId).toBe(
      "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    );
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(api.put).not.toHaveBeenCalled();
  });

  it("keeps a saved preference when the catalog has not verified it yet", async () => {
    api.get.mockResolvedValueOnce(savedReceipt(4, pair));
    const { result } = renderHook(() =>
      usePersistentModelRequest({ principal, conversationId: "conversation-a" }),
    );
    await waitFor(() => expect(result.current.request).toEqual(pair));

    act(() => result.current.invalidateModelRequest());

    expect(result.current.request).toEqual(pair);
    expect(api.put).not.toHaveBeenCalled();
  });

  it("withdraws an explicitly selected unavailable pair without erasing unrelated saved state", async () => {
    api.get
      .mockResolvedValueOnce(savedReceipt(2, null))
      .mockResolvedValueOnce(savedReceipt(2, null));
    api.put.mockResolvedValueOnce({ status: "success", ...savedReceipt(3, pair) });
    const { result } = renderHook(() =>
      usePersistentModelRequest({ principal, conversationId: "conversation-a" }),
    );
    await waitFor(() => expect(result.current.request).toBeNull());

    act(() => result.current.selectModelRequest(pair));
    await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));

    act(() => result.current.invalidateModelRequest());
    await waitFor(() => expect(result.current.request).toBeNull());
  });

  it("reports a failed save instead of claiming the preference is persistent", async () => {
    api.get
      .mockResolvedValueOnce(savedReceipt(2, null))
      .mockResolvedValueOnce(savedReceipt(2, null));
    api.put.mockRejectedValueOnce(new Error("offline"));
    const { result } = renderHook(() =>
      usePersistentModelRequest({ principal, conversationId: "conversation-a" }),
    );
    await waitFor(() => expect(result.current.request).toBeNull());

    act(() => result.current.selectModelRequest(pair));
    await waitFor(() => expect(result.current.preferenceError).toMatch(/not saved/));
    expect(result.current.request).toEqual(pair);
  });
});
