// @vitest-environment jsdom
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useFeedbackCapability } from "./useFeedbackCapability";
import { captureApiPrincipalScope, isCurrentApiPrincipalScope } from "@/lib/api";
import { readFeedbackCapability } from "@/lib/response-feedback-api";
import { AUTH_INVALIDATED_EVENT, AUTH_USER_UPDATED_EVENT } from "@/lib/auth-events";

vi.mock("@/lib/api", () => ({ captureApiPrincipalScope: vi.fn(), isCurrentApiPrincipalScope: vi.fn() }));
vi.mock("@/lib/response-feedback-api", () => ({ readFeedbackCapability: vi.fn() }));
const scope = { tenant_id: "tenant", user_id: "owner", revision: 1 };
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(captureApiPrincipalScope).mockReturnValue(scope);
  vi.mocked(isCurrentApiPrincipalScope).mockReturnValue(true);
});
afterEach(cleanup);

describe("feedback capability presentation admission", () => {
  it("does not discover for an unauthenticated host", () => {
    const { result } = renderHook(() => useFeedbackCapability(undefined, undefined, "thread"));
    expect(result.current).toBe(false);
    expect(readFeedbackCapability).not.toHaveBeenCalled();
  });
  it.each([true, false])("uses verified backend eligibility %s", async enabled => {
    vi.mocked(readFeedbackCapability).mockResolvedValue(enabled);
    const { result } = renderHook(() => useFeedbackCapability("tenant", "owner", "thread"));
    await act(async () => {});
    expect(result.current).toBe(enabled);
    expect(readFeedbackCapability).toHaveBeenCalledTimes(1);
  });
  it("fails closed on discovery rejection", async () => {
    vi.mocked(readFeedbackCapability).mockRejectedValue(new Error("denied"));
    const { result } = renderHook(() => useFeedbackCapability("tenant", "owner", "thread"));
    await act(async () => {});
    expect(result.current).toBe(false);
  });
  it("invalidates admission and cancels on logout", async () => {
    vi.mocked(readFeedbackCapability).mockResolvedValue(true);
    const { result } = renderHook(() => useFeedbackCapability("tenant", "owner", "thread"));
    await waitFor(() => expect(result.current).toBe(true));
    act(() => window.dispatchEvent(new Event(AUTH_INVALIDATED_EVENT)));
    expect(result.current).toBe(false);
    expect(vi.mocked(readFeedbackCapability).mock.calls[0][1].aborted).toBe(true);
    expect(readFeedbackCapability).toHaveBeenCalledTimes(1);
  });
  it("discards a superseded conversation result", async () => {
    let resolve!: (value: boolean) => void;
    vi.mocked(readFeedbackCapability).mockReturnValueOnce(new Promise(done => { resolve = done; }))
      .mockResolvedValueOnce(false);
    const { result, rerender } = renderHook(({ thread }) =>
      useFeedbackCapability("tenant", "owner", thread), { initialProps: { thread: "old" } });
    rerender({ thread: "new" });
    await act(async () => resolve(true));
    expect(result.current).toBe(false);
    expect(vi.mocked(readFeedbackCapability).mock.calls[0][1].aborted).toBe(true);
  });
  it("rechecks after an authenticated user update", async () => {
    vi.mocked(readFeedbackCapability).mockResolvedValueOnce(true).mockResolvedValueOnce(false);
    const { result } = renderHook(() => useFeedbackCapability("tenant", "owner", "thread"));
    await waitFor(() => expect(result.current).toBe(true));
    await act(async () => window.dispatchEvent(new Event(AUTH_USER_UPDATED_EVENT)));
    expect(result.current).toBe(false);
    expect(readFeedbackCapability).toHaveBeenCalledTimes(2);
  });
  it("drops eligibility on cross-tab credential changes", async () => {
    vi.mocked(readFeedbackCapability).mockResolvedValue(true);
    const { result } = renderHook(() => useFeedbackCapability("tenant", "owner", "thread"));
    await waitFor(() => expect(result.current).toBe(true));
    act(() => window.dispatchEvent(new StorageEvent("storage", { key: "user_data" })));
    expect(result.current).toBe(false);
  });
});
