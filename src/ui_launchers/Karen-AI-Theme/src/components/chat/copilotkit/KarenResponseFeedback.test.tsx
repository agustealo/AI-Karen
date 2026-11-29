// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { KarenResponseFeedback } from "./KarenResponseFeedback";
import { readFeedback, submitFeedback } from "@/lib/response-feedback-api";
import { captureApiPrincipalScope, isCurrentApiPrincipalScope } from "@/lib/api";
import { AUTH_INVALIDATED_EVENT } from "@/lib/auth-events";
import { ApiError } from "@/lib/api";

vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {
    constructor(public status: number, message: string) { super(message); }
  },
  captureApiPrincipalScope: vi.fn(),
  isCurrentApiPrincipalScope: vi.fn(),
}));
vi.mock("@/lib/response-feedback-api", () => ({
  readFeedback: vi.fn(), submitFeedback: vi.fn(),
}));

const props = {
  conversationId: "44444444-4444-4444-8444-444444444444",
  messageId: "22222222-2222-5222-8222-222222222222", tenantId: "tenant", userId: "owner",
};
const target = { conversation_id: props.conversationId, assistant_message_id: props.messageId };
const scope = { tenant_id: props.tenantId, user_id: props.userId, revision: 1 };
const state = (revision: number, rating: "helpful" | "not_helpful" | null) =>
  ({ ...target, schema_version: 1 as const, revision, rating });
const receipt = { ...target, idempotency_key: "99999999-9999-4999-8999-999999999999",
  rating: "helpful" as const, revision: 1 };
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}
async function ready(revision = 0, rating: "helpful" | "not_helpful" | null = null) {
  vi.mocked(readFeedback).mockResolvedValueOnce(state(revision, rating));
  render(<KarenResponseFeedback {...props} />);
  return screen.findByRole("button", { name: "Helpful" });
}
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(captureApiPrincipalScope).mockReturnValue(scope);
  vi.mocked(isCurrentApiPrincipalScope).mockReturnValue(true);
  vi.stubGlobal("crypto", { randomUUID: () => receipt.idempotency_key });
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("governed response feedback controls", () => {
  it("requires readback and prevents duplicate mutations before reconciliation", async () => {
    const button = await ready();
    const pending = deferred<typeof receipt>();
    vi.mocked(submitFeedback).mockReturnValueOnce(pending.promise);
    vi.mocked(readFeedback).mockResolvedValueOnce(state(1, "helpful"));
    act(() => { fireEvent.click(button); fireEvent.click(button); });
    expect(submitFeedback).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("Feedback saved.")).toBeNull();
    await act(async () => pending.resolve(receipt));
    expect(await screen.findByText("Feedback saved.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Helpful" }).getAttribute("aria-pressed")).toBe("true");
  });
  it("keeps the focused rating button mounted and blocks activation during save and readback", async () => {
    const button = await ready();
    const mutation = deferred<typeof receipt>();
    const readback = deferred<ReturnType<typeof state>>();
    vi.mocked(submitFeedback).mockReturnValueOnce(mutation.promise);
    vi.mocked(readFeedback).mockReturnValueOnce(readback.promise);
    button.focus();
    fireEvent.click(button);
    expect(screen.getByRole("button", { name: "Helpful" })).toBe(button);
    expect(document.activeElement).toBe(button);
    expect(button.getAttribute("aria-disabled")).toBe("true");
    expect(button.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(screen.getByRole("button", { name: "Not helpful" }));
    expect(submitFeedback).toHaveBeenCalledTimes(1);
    await act(async () => mutation.resolve(receipt));
    expect(screen.getByText("Checking current feedback…")).toBeTruthy();
    expect(document.activeElement).toBe(button);
    expect(button.getAttribute("aria-disabled")).toBe("true");
    fireEvent.click(button);
    expect(submitFeedback).toHaveBeenCalledTimes(1);
    await act(async () => readback.resolve(state(1, "helpful")));
    expect(screen.getByText("Feedback saved.")).toBeTruthy();
    expect(document.activeElement).toBe(button);
    expect(button.getAttribute("aria-disabled")).toBe("false");
    expect(button.getAttribute("aria-pressed")).toBe("true");
  });
  it("does not steal focus when feedback reconciliation finishes", async () => {
    const pending = deferred<typeof receipt>();
    vi.mocked(readFeedback).mockResolvedValueOnce(state(0, null)).mockResolvedValueOnce(state(1, "helpful"));
    vi.mocked(submitFeedback).mockReturnValueOnce(pending.promise);
    render(<><KarenResponseFeedback {...props} /><button type="button">Other action</button></>);
    const button = await screen.findByRole("button", { name: "Helpful" });
    button.focus();
    fireEvent.click(button);
    const other = screen.getByRole("button", { name: "Other action" });
    other.focus();
    await act(async () => pending.resolve(receipt));
    expect(screen.getByText("Feedback saved.")).toBeTruthy();
    expect(document.activeElement).toBe(other);
  });
  it("clears an existing rating with its current revision", async () => {
    const button = await ready(2, "helpful");
    vi.mocked(submitFeedback).mockResolvedValueOnce({ ...receipt, rating: null, revision: 3 });
    vi.mocked(readFeedback).mockResolvedValueOnce(state(3, null));
    fireEvent.click(button);
    await screen.findByText("Feedback saved.");
    expect(vi.mocked(submitFeedback).mock.calls[0][0]).toMatchObject({ expected_revision: 2, rating: null });
    expect(screen.getByRole("button", { name: "Helpful" }).getAttribute("aria-pressed")).toBe("false");
  });
  it.each([new Error("lost response"), new ApiError(409, "conflict")])(
    "reconciles an uncertain or conflicting save without replay", async error => {
      const button = await ready();
      vi.mocked(submitFeedback).mockRejectedValueOnce(error);
      vi.mocked(readFeedback).mockResolvedValueOnce(state(1, "not_helpful"));
      fireEvent.click(button);
      await waitFor(() => expect(screen.getByRole("button", { name: "Not helpful" }).getAttribute("aria-pressed")).toBe("true"));
      expect(submitFeedback).toHaveBeenCalledTimes(1);
      expect(screen.queryByText("Feedback saved.")).toBeNull();
    },
  );
  it("rejects readback older than a committed receipt", async () => {
    const button = await ready();
    vi.mocked(submitFeedback).mockResolvedValueOnce(receipt);
    vi.mocked(readFeedback).mockResolvedValueOnce(state(0, null));
    fireEvent.click(button);
    await screen.findByRole("button", { name: "Check feedback access" });
    expect(screen.queryByRole("button", { name: "Helpful" })).toBeNull();
  });
  it("discards a late receipt after authentication invalidation", async () => {
    const button = await ready();
    const pending = deferred<typeof receipt>();
    vi.mocked(submitFeedback).mockReturnValueOnce(pending.promise);
    fireEvent.click(button);
    const signal = vi.mocked(submitFeedback).mock.calls[0][2];
    act(() => window.dispatchEvent(new Event(AUTH_INVALIDATED_EVENT)));
    expect(signal.aborted).toBe(true);
    await act(async () => pending.resolve(receipt));
    expect(readFeedback).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("Feedback saved.")).toBeNull();
  });
  it("aborts readback on unmount", async () => {
    const pending = deferred<ReturnType<typeof state>>();
    vi.mocked(readFeedback).mockReturnValueOnce(pending.promise);
    const mounted = render(<KarenResponseFeedback {...props} />);
    const signal = vi.mocked(readFeedback).mock.calls[0][2];
    mounted.unmount();
    expect(signal.aborted).toBe(true);
    await act(async () => pending.resolve(state(0, null)));
    expect(submitFeedback).not.toHaveBeenCalled();
  });
  it("never exposes rating buttons if initial access is denied", async () => {
    vi.mocked(readFeedback).mockRejectedValueOnce(new ApiError(403, "denied"));
    render(<KarenResponseFeedback {...props} />);
    await screen.findByRole("button", { name: "Check feedback access" });
    expect(screen.queryByRole("button", { name: "Helpful" })).toBeNull();
    expect(submitFeedback).not.toHaveBeenCalled();
  });
});
