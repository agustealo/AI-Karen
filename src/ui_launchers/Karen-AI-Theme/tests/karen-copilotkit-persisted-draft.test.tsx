import React from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const backend = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock("@/lib/api", () => ({
  apiClient: backend,
  ApiError: class ApiError extends Error {
    status: number;
    constructor(status: number, message: string) {
      super(message);
      this.status = status;
    }
  },
}));

import { ApiError } from "@/lib/api";
import { reconcileDraftText, useKarenPersistedDraft } from "@/components/chat/copilotkit/useKarenPersistedDraft";

const CONV = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const TARGET = "/api/conversations/" + CONV + "/draft";

const ATTACHMENT = { source_id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", revision: "a".repeat(64) };

function Surface({ conversationId = CONV }: { conversationId?: string } = {}) {
  const draft = useKarenPersistedDraft(conversationId);
  const [clearConfirmed, setClearConfirmed] = React.useState<boolean | null>(null);
  const [submissionId, setSubmissionId] = React.useState<string | null>(null);
  return <div>
    <span data-testid="attachments">{JSON.stringify(draft.attachments)}</span>
    <button onClick={() => draft.updateAttachments([ATTACHMENT])}>Attach file</button>
    <button onClick={() => draft.updateAttachments([])}>Remove files</button>
    <span data-testid="clear-confirmed">{String(clearConfirmed)}</span>
    <span data-testid="submission-id">{submissionId ?? "none"}</span>
    <button onClick={() => void draft.prepareRevisionSubmission(draft.draft).then(setSubmissionId)}>
      Prepare governed submission
    </button>
    <button onClick={() => void draft.refreshSubmittedDraft()}>Refresh submitted draft</button>
    <button onClick={() => void draft.prepareRevisionSubmission("Retired callback text").then(setSubmissionId)}>
      Replay stale submission callback
    </button>
    <button onClick={() => {
      void draft.clearBeforeSubmit(draft.draft).then(setClearConfirmed);
    }}>Confirm durable clear</button>
    <button onClick={() => {
      void draft.prepareSubmission(draft.draft).then(setClearConfirmed);
    }}>Submit with pending changes</button>
    <button onClick={() => {
      const text = draft.draft;
      void draft.prepareSubmission(text).then(setClearConfirmed);
      draft.setText("");
    }}>Submit then optimistic clear</button>
    <button onClick={() => draft.setText(draft.draft)}>
      Replay unchanged controlled value
    </button>
    <span data-testid="draft-status">{draft.status}</span>
    <span data-testid="draft-synced">{String(draft.synced)}</span>
    <textarea aria-label="Saved draft" value={draft.draft}
      onChange={e => draft.setText(e.target.value)} />
    <button onClick={draft.retry}>Retry</button>
    <button onClick={draft.discardAndReload}>Reload saved</button>
  </div>;
}

beforeEach(() => {
  backend.get.mockReset().mockResolvedValue({ text: "Persisted earlier", revision: 4, attachment_references: [] });
  backend.put.mockReset().mockImplementation(
    async (_path: string, payload: { text: string; expected_revision: number; attachment_references: typeof ATTACHMENT[] }) =>
      ({ text: payload.text, revision: payload.expected_revision + 1, attachment_references: payload.attachment_references }),
  );
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("CK-07E6 authenticated composer draft hook", () => {
  it("hydrates only from backend and autosaves a verified CAS receipt", async () => {
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("ready"));
    const input = screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement;
    expect(input.value).toBe("Persisted earlier");
    fireEvent.change(input, { target: { value: "New in this window" } });
    expect(screen.getByTestId("draft-synced").textContent).toBe("false");
    await waitFor(() => expect(backend.put).toHaveBeenCalledWith(
      TARGET, { text: "New in this window", expected_revision: 4, attachment_references: [] },
      expect.objectContaining({ signal: expect.any(Object) }),
    ), { timeout: 4000 });
    await waitFor(() => expect(screen.getByTestId("draft-synced").textContent)
      .toBe("true"));
    expect(input.value).toBe("New in this window");
    expect(backend.get).toHaveBeenCalledWith(TARGET + "?include_attachments=true");
  });

  it("saves and clears a just-typed message on the first Enter without debounce wait", async () => {
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    fireEvent.change(screen.getByRole("textbox", { name: "Saved draft" }), {
      target: { value: "Send immediately without repeated Enter" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Submit with pending changes" }));
    await waitFor(() => expect(screen.getByTestId("clear-confirmed").textContent).toBe("true"));
    expect(backend.put).toHaveBeenCalledTimes(2);
    expect(backend.put.mock.calls[0][1]).toEqual({
      text: "Send immediately without repeated Enter", expected_revision: 4, attachment_references: [],
    });
    expect(backend.put.mock.calls[1][1]).toEqual({
      text: "", expected_revision: 5, attachment_references: [],
    });
    expect((screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement).value).toBe("");
  });

  it("safely saves and clears when input is optimistically cleared during submit gesture", async () => {
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    fireEvent.change(screen.getByRole("textbox", { name: "Saved draft" }), {
      target: { value: "Tell me about myself" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Submit then optimistic clear" }));
    await waitFor(() => expect(screen.getByTestId("clear-confirmed").textContent).toBe("true"));
    expect(backend.put).toHaveBeenCalledTimes(2);
    expect(backend.put.mock.calls[0][1]).toEqual({
      text: "Tell me about myself", expected_revision: 4, attachment_references: [],
    });
    expect(backend.put.mock.calls[1][1]).toEqual({
      text: "", expected_revision: 5, attachment_references: [],
    });
    expect((screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement).value).toBe("");
  });

  it("keeps the second prompt revision correct after CopilotKit replays an unchanged empty composer", async () => {
    backend.get.mockResolvedValueOnce({ text: "", revision: 0, attachment_references: [] });
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    const input = screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement;

    fireEvent.change(input, { target: { value: "First question" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit with pending changes" }));
    await waitFor(() => expect(screen.getByTestId("clear-confirmed").textContent).toBe("true"));
    expect(backend.put).toHaveBeenCalledTimes(2);
    expect(input.value).toBe("");
    expect(screen.getByTestId("draft-synced").textContent).toBe("true");

    // Model completion and SDK controlled-input re-render can send the same
    // empty value. Do not treat that as a dirty change or write revision 3.
    fireEvent.click(screen.getByRole("button", { name: "Replay unchanged controlled value" }));
    expect(screen.getByTestId("draft-synced").textContent).toBe("true");
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 600));
    });
    expect(backend.put).toHaveBeenCalledTimes(2);

    fireEvent.change(input, { target: { value: "Tell me more about myself" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit with pending changes" }));
    await waitFor(() => expect(backend.put).toHaveBeenCalledTimes(4));
    await waitFor(() => expect(input.value).toBe(""));
    await waitFor(() => expect(screen.getByTestId("draft-synced").textContent).toBe("true"));
    expect(backend.put.mock.calls.map(call => call[1])).toEqual([
      { text: "First question", expected_revision: 0, attachment_references: [] },
      { text: "", expected_revision: 1, attachment_references: [] },
      { text: "Tell me more about myself", expected_revision: 2, attachment_references: [] },
      { text: "", expected_revision: 3, attachment_references: [] },
    ]);
    expect(input.value).toBe("");
    expect(screen.getByTestId("draft-synced").textContent).toBe("true");
  });

  it("does not retry a rejected draft write merely because the SDK repeats identical local text", async () => {
    backend.put.mockRejectedValueOnce(new ApiError(409, "another tab changed the draft"));
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    const input = screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "Private text to preserve" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit with pending changes" }));
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("conflict"));
    fireEvent.click(screen.getByRole("button", { name: "Replay unchanged controlled value" }));
    expect(input.value).toBe("Private text to preserve");
    expect(backend.put).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("draft-status").textContent).toBe("conflict");
    expect(screen.getByTestId("draft-synced").textContent).toBe("false");
  });

  it("reuses an in-flight autosave instead of racing a duplicate CAS write", async () => {
    let finishSave!: (receipt: { text: string; revision: number; attachment_references: { source_id: string; revision: string }[] }) => void;
    backend.put.mockImplementationOnce(
      () => new Promise(resolve => { finishSave = resolve; }),
    );
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    fireEvent.change(screen.getByRole("textbox", { name: "Saved draft" }), {
      target: { value: "One pending save" },
    });
    await waitFor(() => expect(backend.put).toHaveBeenCalledTimes(1), { timeout: 4000 });
    fireEvent.click(screen.getByRole("button", { name: "Submit with pending changes" }));
    expect(backend.put).toHaveBeenCalledTimes(1);
    await act(async () => finishSave({ text: "One pending save", revision: 5, attachment_references: [] }));
    await waitFor(() => expect(screen.getByTestId("clear-confirmed").textContent).toBe("true"));
    expect(backend.put).toHaveBeenCalledTimes(2);
    expect(backend.put.mock.calls[1][1]).toEqual({
      text: "", expected_revision: 5, attachment_references: [],
    });
  });

  it("recovers a committed save whose 502 receipt was lost using exactly one authenticated readback", async () => {
    backend.get.mockResolvedValueOnce({ text: "Persisted earlier", revision: 4, attachment_references: [] })
      .mockResolvedValueOnce({ text: "Send exactly once", revision: 5, attachment_references: [] });
    backend.put.mockRejectedValueOnce(new ApiError(502, "gateway lost CAS receipt"));
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    fireEvent.change(screen.getByRole("textbox", { name: "Saved draft" }), {
      target: { value: "Send exactly once" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Submit with pending changes" }));
    await waitFor(() => expect(screen.getByTestId("clear-confirmed").textContent).toBe("true"));
    expect(backend.get).toHaveBeenCalledTimes(2);
    expect(backend.put).toHaveBeenCalledTimes(2);
    expect(backend.put.mock.calls[0][1]).toEqual({
      text: "Send exactly once", expected_revision: 4, attachment_references: [],
    });
    expect(backend.put.mock.calls[1][1]).toEqual({
      text: "", expected_revision: 5, attachment_references: [],
    });
    expect((screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement).value).toBe("");
  });

  it("recovers a committed clear whose 502 receipt was lost without repeating that PUT", async () => {
    backend.get.mockResolvedValueOnce({ text: "Persisted earlier", revision: 4, attachment_references: [] })
      .mockResolvedValueOnce({ text: "", revision: 6, attachment_references: [] });
    backend.put.mockImplementationOnce(
      async (_path: string, payload: { text: string; expected_revision: number; attachment_references: typeof ATTACHMENT[] }) =>
        ({ text: payload.text, revision: payload.expected_revision + 1, attachment_references: payload.attachment_references }),
    ).mockRejectedValueOnce(new ApiError(502, "clear receipt lost"));
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    fireEvent.change(screen.getByRole("textbox", { name: "Saved draft" }), {
      target: { value: "Send after confirmed clear" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Submit with pending changes" }));
    await waitFor(() => expect(screen.getByTestId("clear-confirmed").textContent).toBe("true"));
    expect(backend.get).toHaveBeenCalledTimes(2);
    expect(backend.put).toHaveBeenCalledTimes(2);
    expect(backend.put.mock.calls[1][1]).toEqual({ text: "", expected_revision: 5, attachment_references: [] });
    expect((screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement).value).toBe("");
  });

  it("never treats a lost write receipt as success when server readback stayed at the old revision", async () => {
    backend.get.mockResolvedValueOnce({ text: "Persisted earlier", revision: 4, attachment_references: [] })
      .mockResolvedValueOnce({ text: "Persisted earlier", revision: 4, attachment_references: [] });
    backend.put.mockRejectedValueOnce(new ApiError(502, "unknown commit outcome"));
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    fireEvent.change(screen.getByRole("textbox", { name: "Saved draft" }), {
      target: { value: "Unsent message stays editable" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Submit with pending changes" }));
    await waitFor(() => expect(screen.getByTestId("clear-confirmed").textContent).toBe("false"));
    expect(backend.put).toHaveBeenCalledTimes(1);
    expect(backend.get).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId("draft-status").textContent).toBe("unavailable");
    expect((screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement).value)
      .toBe("Unsent message stays editable");
  });

  it("does not clear or submit a just-typed message after a 409 CAS conflict", async () => {
    backend.put.mockRejectedValueOnce(new ApiError(409, "stale"));
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    fireEvent.change(screen.getByRole("textbox", { name: "Saved draft" }), {
      target: { value: "Keep this on conflict" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Submit with pending changes" }));
    await waitFor(() => expect(screen.getByTestId("clear-confirmed").textContent).toBe("false"));
    expect(backend.put).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("draft-status").textContent).toBe("conflict");
    expect((screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement).value).toBe("Keep this on conflict");
  });

  it("refuses to clear old submitted text if a newer edit arrived during flush", async () => {
    let finishSave!: (receipt: { text: string; revision: number; attachment_references: { source_id: string; revision: string }[] }) => void;
    backend.put.mockImplementationOnce(
      () => new Promise(resolve => { finishSave = resolve; }),
    );
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    const input = screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "Earlier prompt" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit with pending changes" }));
    expect(backend.put).toHaveBeenCalledTimes(1);
    fireEvent.change(input, { target: { value: "Newer private text" } });
    await act(async () => finishSave({ text: "Earlier prompt", revision: 5, attachment_references: [] }));
    await waitFor(() => expect(screen.getByTestId("clear-confirmed").textContent).toBe("false"));
    expect(input.value).toBe("Newer private text");
    expect(backend.put.mock.calls.filter((call) => call[1].text === "")).toHaveLength(0);
  });

  it("preserves local text on a stale-tab conflict, never overwrites another window", async () => {
    backend.put.mockRejectedValueOnce(new ApiError(409, "changed elsewhere"));
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("ready"));
    const input = screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "My unsent private changes" } });
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("conflict"), { timeout: 4000 });
    expect(input.value).toBe("My unsent private changes");
    expect(screen.getByTestId("draft-synced").textContent).toBe("false");
    expect(backend.put).toHaveBeenCalledTimes(1);
  });

  it("refreshes saved contents on focus when no local unsent edits exist", async () => {
    backend.get.mockResolvedValueOnce({ text: "Old tab", revision: 1, attachment_references: [] })
      .mockResolvedValueOnce({ text: "Edited from second tab", revision: 2, attachment_references: [] });
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("ready"));
    expect((screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement).value)
      .toBe("Old tab");
    fireEvent(window, new Event("focus"));
    await waitFor(() => expect(backend.get).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(
      (screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement).value,
    ).toBe("Edited from second tab"));
    expect(backend.put).not.toHaveBeenCalled();
  });

  it("never lets an older focus read overwrite a later authenticated response", async () => {
    let finishOld!: (result: { text: string; revision: number; attachment_references: { source_id: string; revision: string }[] }) => void;
    backend.get.mockResolvedValueOnce({ text: "Initial", revision: 1, attachment_references: [] })
      .mockImplementationOnce(() => new Promise(resolve => {
        finishOld = resolve;
      }))
      .mockResolvedValueOnce({ text: "Newer cross-window state", revision: 2, attachment_references: [] });
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("ready"));
    fireEvent(window, new Event("focus"));
    await waitFor(() => expect(backend.get).toHaveBeenCalledTimes(2));
    fireEvent(window, new Event("focus"));
    await waitFor(() => expect(backend.get).toHaveBeenCalledTimes(3));
    const input = screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement;
    await waitFor(() => expect(input.value).toBe("Newer cross-window state"));
    await act(async () => finishOld({ text: "Older response", revision: 1, attachment_references: [] }));
    expect(input.value).toBe("Newer cross-window state");
    expect(screen.getByTestId("draft-synced").textContent).toBe("true");
  });

  it("ignores a read started before a successfully committed draft write", async () => {
    let finishOld!: (result: { text: string; revision: number; attachment_references: { source_id: string; revision: string }[] }) => void;
    backend.get.mockResolvedValueOnce({ text: "Initial", revision: 4, attachment_references: [] })
      .mockImplementationOnce(() => new Promise(resolve => {
        finishOld = resolve;
      }));
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("ready"));
    fireEvent(window, new Event("focus"));
    await waitFor(() => expect(backend.get).toHaveBeenCalledTimes(2));
    const input = screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "Locally confirmed revision five" } });
    await waitFor(() => expect(screen.getByTestId("draft-synced").textContent)
      .toBe("true"), { timeout: 4000 });
    expect(backend.put).toHaveBeenCalledWith(
      TARGET, { text: "Locally confirmed revision five", expected_revision: 4, attachment_references: [] },
      expect.objectContaining({ signal: expect.any(Object) }),
    );
    await act(async () => finishOld({ text: "Obsolete revision four", revision: 4, attachment_references: [] }));
    expect(input.value).toBe("Locally confirmed revision five");
    expect(screen.getByTestId("draft-status").textContent).toBe("ready");
  });

  it("fails closed if a new server read regresses a confirmed CAS revision", async () => {
    backend.get.mockResolvedValueOnce({ text: "Current revision", revision: 9, attachment_references: [] })
      .mockResolvedValueOnce({ text: "Rolled-back data", revision: 8, attachment_references: [] });
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("ready"));
    fireEvent(window, new Event("focus"));
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("unavailable"));
    const input = screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement;
    expect(input.value).toBe("Current revision");
    expect(screen.getByTestId("draft-synced").textContent).toBe("false");
    expect(backend.put).not.toHaveBeenCalled();
  });

  it("confirms a revision-fenced empty draft before permitting inference", async () => {
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("ready"));
    fireEvent.click(screen.getByRole("button", { name: "Confirm durable clear" }));
    await waitFor(() => expect(backend.put).toHaveBeenCalledWith(
      TARGET, { text: "", expected_revision: 4, attachment_references: [] },
      expect.objectContaining({ signal: expect.any(Object) }),
    ));
    await waitFor(() => expect(screen.getByTestId("clear-confirmed").textContent)
      .toBe("true"));
    expect((screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement).value)
      .toBe("");
    expect(screen.getByTestId("draft-synced").textContent).toBe("true");
  });

  it("retains new whitespace-only edits while a durable send-clear is in flight", async () => {
    let finishClear!: (reply: { text: string; revision: number; attachment_references: { source_id: string; revision: string }[] }) => void;
    backend.put.mockImplementationOnce(() => new Promise(resolve => {
      finishClear = resolve;
    }));
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("ready"));
    fireEvent.click(screen.getByRole("button", { name: "Confirm durable clear" }));
    await waitFor(() => expect(backend.put).toHaveBeenCalledTimes(1));
    const input = screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "  Persisted earlier  " } });
    await act(async () => finishClear({ text: "", revision: 5, attachment_references: [] }));
    expect(input.value).toBe("  Persisted earlier  ");
    await waitFor(() => expect(backend.put).toHaveBeenCalledWith(
      TARGET, { text: "  Persisted earlier  ", expected_revision: 5, attachment_references: [] },
      expect.objectContaining({ signal: expect.any(Object) }),
    ), { timeout: 4000 });
  });

  it("refuses send clearance when another window already advanced the revision", async () => {
    backend.put.mockRejectedValueOnce(new ApiError(409, "another window wrote"));
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("ready"));
    fireEvent.click(screen.getByRole("button", { name: "Confirm durable clear" }));
    await waitFor(() => expect(screen.getByTestId("clear-confirmed").textContent)
      .toBe("false"));
    expect(screen.getByTestId("draft-status").textContent).toBe("conflict");
    expect((screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement).value)
      .toBe("Persisted earlier");
  });

  it("fails closed when draft storage cannot be read; never fakes a save", async () => {
    backend.get.mockRejectedValueOnce(new ApiError(503, "storage outage"));
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("unavailable"));
    expect(screen.getByTestId("draft-synced").textContent).toBe("false");
    expect(backend.put).not.toHaveBeenCalled();
  });

  it("recovers typed text after initial 503 using the real server revision", async () => {
    backend.get.mockRejectedValueOnce(new ApiError(503, "storage outage"))
      .mockResolvedValueOnce({ text: "", revision: 0, attachment_references: [] });
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("unavailable"));
    fireEvent.change(screen.getByRole("textbox", { name: "Saved draft" }), {
      target: { value: "Written while offline" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("ready"));
    await waitFor(() => expect(backend.put).toHaveBeenCalledWith(
      TARGET, { text: "Written while offline", expected_revision: 0, attachment_references: [] },
      expect.objectContaining({ signal: expect.any(Object) }),
    ), { timeout: 4000 });
    await waitFor(() => expect(screen.getByTestId("draft-synced").textContent)
      .toBe("true"));
  });

  it("does not overwrite locally written text if recovery finds an existing remote draft", async () => {
    backend.get.mockRejectedValueOnce(new ApiError(503, "storage outage"))
      .mockResolvedValueOnce({ text: "Remote saved draft", revision: 7, attachment_references: [] });
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("unavailable"));
    fireEvent.change(screen.getByRole("textbox", { name: "Saved draft" }), {
      target: { value: "Local unsaved message" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("conflict"));
    expect((screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement).value)
      .toBe("Local unsaved message");
    expect(screen.getByTestId("draft-synced").textContent).toBe("false");
    expect(backend.put).not.toHaveBeenCalled();
  });

  it("recovers from a failed first read using an authenticated reread, without a fake save", async () => {
    backend.get.mockRejectedValueOnce(new ApiError(503, "temporarily unavailable"))
      .mockResolvedValueOnce({ text: "Saved after recovery", revision: 3, attachment_references: [] });
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("unavailable"));
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("ready"));
    expect(backend.get).toHaveBeenCalledTimes(2);
    expect(backend.put).not.toHaveBeenCalled();
    expect(screen.getByTestId("draft-synced").textContent).toBe("true");
    expect((screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement).value)
      .toBe("Saved after recovery");
  });

  it("rereads a clean draft after refresh failure rather than claiming a save", async () => {
    backend.get.mockResolvedValueOnce({ text: "Known", revision: 5, attachment_references: [] })
      .mockRejectedValueOnce(new ApiError(503, "read unavailable"))
      .mockResolvedValueOnce({ text: "Changed elsewhere", revision: 6, attachment_references: [] });
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("ready"));
    fireEvent(window, new Event("focus"));
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("unavailable"));
    expect(screen.getByTestId("draft-synced").textContent).toBe("false");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("ready"));
    expect(backend.get).toHaveBeenCalledTimes(3);
    expect(backend.put).not.toHaveBeenCalled();
    expect((screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement).value)
      .toBe("Changed elsewhere");
    expect(screen.getByTestId("draft-synced").textContent).toBe("true");
  });

  it("retries a rejected dirty CAS write without discarding unsent edits", async () => {
    backend.put.mockRejectedValueOnce(new ApiError(503, "write unavailable"));
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("ready"));
    fireEvent.change(screen.getByRole("textbox", { name: "Saved draft" }), {
      target: { value: "Unsent preserved" },
    });
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("unavailable"), { timeout: 4000 });
    expect((screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement).value)
      .toBe("Unsent preserved");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(backend.put).toHaveBeenCalledTimes(2), { timeout: 4000 });
    expect(backend.put).toHaveBeenLastCalledWith(
      TARGET, { text: "Unsent preserved", expected_revision: 4, attachment_references: [] },
      expect.objectContaining({ signal: expect.any(Object) }),
    );
    await waitFor(() => expect(screen.getByTestId("draft-synced").textContent)
      .toBe("true"));
  });

  it("refuses invalid backend receipt before trusting any saved text", async () => {
    backend.get.mockResolvedValueOnce({
      text: "Untrusted long content", revision: -3,
    });
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent)
      .toBe("unavailable"));
    expect(backend.put).not.toHaveBeenCalled();
  });
});

describe("Attachment-aware draft persistence", () => {
  it("restores references, blocks clearing for inference, and saves explicit removal", async () => {
    backend.get.mockResolvedValueOnce({ text: "Keep this text", revision: 4, attachment_references: [ATTACHMENT] });
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    expect(screen.getByTestId("attachments").textContent).toBe(JSON.stringify([ATTACHMENT]));
    fireEvent.click(screen.getByRole("button", { name: "Submit with pending changes" }));
    await waitFor(() => expect(screen.getByTestId("clear-confirmed").textContent).toBe("false"));
    expect(backend.put).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Remove files" }));
    await waitFor(() => expect(backend.put).toHaveBeenCalledWith(TARGET,
      { text: "Keep this text", expected_revision: 4, attachment_references: [] },
      expect.objectContaining({ signal: expect.any(Object) })), { timeout: 4000 });
    await waitFor(() => expect(screen.getByTestId("draft-synced").textContent).toBe("true"));
  });

  it("rejects a receipt that acknowledges text and revision but silently drops attachments", async () => {
    backend.put.mockResolvedValueOnce({ text: "Persisted earlier", revision: 5, attachment_references: [] });
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    fireEvent.click(screen.getByRole("button", { name: "Attach file" }));
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("unavailable"), { timeout: 4000 });
    expect(screen.getByTestId("draft-synced").textContent).toBe("false");
    expect(screen.getByTestId("attachments").textContent).toBe(JSON.stringify([ATTACHMENT]));
  });

  it("rejects uncertain write readback when the reference set does not match", async () => {
    backend.put.mockRejectedValueOnce(new ApiError(503, "receipt lost"));
    backend.get.mockResolvedValueOnce({ text: "Persisted earlier", revision: 4, attachment_references: [] })
      .mockResolvedValueOnce({ text: "Persisted earlier", revision: 5, attachment_references: [] });
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    fireEvent.click(screen.getByRole("button", { name: "Attach file" }));
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("unavailable"), { timeout: 4000 });
    expect(screen.getByTestId("draft-synced").textContent).toBe("false");
    expect(screen.getByTestId("attachments").textContent).toBe(JSON.stringify([ATTACHMENT]));
    expect(backend.put).toHaveBeenCalledTimes(1);
  });
});

describe("Attachment mutation concurrency", () => {
  it("drains a removal during an in-flight attachment save under the next confirmed revision", async () => {
    let finish!: (receipt: unknown) => void;
    backend.put.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    fireEvent.click(screen.getByRole("button", { name: "Attach file" }));
    await waitFor(() => expect(backend.put).toHaveBeenCalledTimes(1), { timeout: 4000 });
    expect(backend.put.mock.calls[0][1]).toEqual({
      text: "Persisted earlier", expected_revision: 4, attachment_references: [ATTACHMENT],
    });
    fireEvent.click(screen.getByRole("button", { name: "Remove files" }));
    await act(async () => finish({ text: "Persisted earlier", revision: 5, attachment_references: [ATTACHMENT] }));
    await waitFor(() => expect(backend.put).toHaveBeenCalledTimes(2), { timeout: 4000 });
    expect(backend.put.mock.calls[1][1]).toEqual({
      text: "Persisted earlier", expected_revision: 5, attachment_references: [],
    });
    await waitFor(() => expect(screen.getByTestId("draft-synced").textContent).toBe("true"));
    expect(screen.getByTestId("attachments").textContent).toBe("[]");
  });

  it("does not apply a late attachment save receipt to a newly opened conversation", async () => {
    const other = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
    let finish!: (receipt: unknown) => void;
    backend.get.mockResolvedValueOnce({ text: "Original", revision: 4, attachment_references: [] })
      .mockResolvedValueOnce({ text: "Other conversation", revision: 8, attachment_references: [] });
    backend.put.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    const view = render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    fireEvent.click(screen.getByRole("button", { name: "Attach file" }));
    await waitFor(() => expect(backend.put).toHaveBeenCalledTimes(1), { timeout: 4000 });
    view.rerender(<Surface conversationId={other} />);
    await waitFor(() => expect((screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement).value).toBe("Other conversation"));
    await act(async () => finish({ text: "Original", revision: 5, attachment_references: [ATTACHMENT] }));
    expect(screen.getByTestId("attachments").textContent).toBe("[]");
    expect(screen.getByTestId("draft-synced").textContent).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "Attach file" }));
    await waitFor(() => expect(backend.put).toHaveBeenCalledTimes(2), { timeout: 4000 });
    expect(backend.put.mock.calls[1][0]).toBe("/api/conversations/" + other + "/draft");
    expect(backend.put.mock.calls[1][1]).toEqual({
      text: "Other conversation", expected_revision: 8, attachment_references: [ATTACHMENT],
    });
  });
});


it("retains the exact saved draft revision until canonical retirement and readback", async () => {
  render(<Surface />);
  await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
  const input = screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement;
  fireEvent.change(input, { target: { value: "Governed question" } });
  fireEvent.click(screen.getByRole("button", { name: "Prepare governed submission" }));
  await waitFor(() => expect(screen.getByTestId("submission-id").textContent).toBe("draft-v1-5"));
  expect(backend.put).toHaveBeenCalledTimes(1);
  expect(input.value).toBe("Governed question");
  fireEvent.click(screen.getByRole("button", { name: "Prepare governed submission" }));
  await waitFor(() => expect(screen.getByTestId("submission-id").textContent).toBe("draft-v1-5"));
  expect(backend.put).toHaveBeenCalledTimes(1);
  backend.get.mockResolvedValueOnce({ text: "", revision: 6, attachment_references: [] });
  fireEvent.click(screen.getByRole("button", { name: "Refresh submitted draft" }));
  await waitFor(() => expect(input.value).toBe(""));
  expect(backend.put).toHaveBeenCalledTimes(1);
});


it("does not reconstruct a retired draft from a stale governed submit callback", async () => {
  backend.get.mockResolvedValueOnce({ text: "", revision: 8, attachment_references: [] });
  render(<Surface />);
  await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
  await act(async () => fireEvent.click(screen.getByRole("button", {
    name: "Replay stale submission callback",
  })));
  expect(screen.getByTestId("submission-id").textContent).toBe("none");
  expect(backend.put).not.toHaveBeenCalled();
  expect((screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement).value).toBe("");
});


it("D6: flushes final typed text cleanly when Enter/submit races an in-flight debounced PUT", async () => {
  let finishFirstPut!: (receipt: {
    text: string;
    revision: number;
    attachment_references: { source_id: string; revision: string }[];
  }) => void;
  backend.put
    .mockImplementationOnce(() => new Promise(resolve => { finishFirstPut = resolve; }))
    .mockImplementationOnce(
      async (_path: string, payload: { text: string; expected_revision: number; attachment_references: [] }) => ({
        text: payload.text,
        revision: payload.expected_revision + 1,
        attachment_references: payload.attachment_references,
      }),
    );

  render(<Surface />);
  await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
  const input = screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement;

  // 1. User types prefix; debounced PUT /draft (rev 4 -> 5) fires and stays in flight
  fireEvent.change(input, { target: { value: "Rapid prefix" } });
  await waitFor(() => expect(backend.put).toHaveBeenCalledTimes(1), { timeout: 2500 });

  // 2. While first PUT is still in flight, user finishes typing and immediately submits (Enter)
  fireEvent.change(input, { target: { value: "Rapid prefix complete" } });
  fireEvent.click(screen.getByRole("button", { name: "Prepare governed submission" }));

  // 3. First PUT resolves for "Rapid prefix" -> flush MUST chain the second CAS PUT (rev 5 -> 6)
  await act(async () => {
    finishFirstPut({ text: "Rapid prefix", revision: 5, attachment_references: [] });
  });

  await waitFor(() => expect(screen.getByTestId("submission-id").textContent).toBe("draft-v1-6"));
  expect(backend.put).toHaveBeenCalledTimes(2);
  expect(backend.put.mock.calls[1][1]).toEqual({
    text: "Rapid prefix complete",
    expected_revision: 5,
    attachment_references: [],
  });
});


it("D6: drains trailing newline echo during Enter flush without rejecting the submission", async () => {
  let finishFirstPut!: (receipt: {
    text: string;
    revision: number;
    attachment_references: { source_id: string; revision: string }[];
  }) => void;
  backend.put
    .mockImplementationOnce(() => new Promise(resolve => { finishFirstPut = resolve; }))
    .mockImplementationOnce(
      async (_path: string, payload: { text: string; expected_revision: number; attachment_references: [] }) => ({
        text: payload.text,
        revision: payload.expected_revision + 1,
        attachment_references: payload.attachment_references,
      }),
    );

  render(<Surface />);
  await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
  const input = screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement;

  fireEvent.change(input, { target: { value: "Immediate enter prompt" } });
  fireEvent.click(screen.getByRole("button", { name: "Prepare governed submission" }));
  expect(backend.put).toHaveBeenCalledTimes(1);

  // Simulate Enter inserting a trailing newline while PUT #1 is in flight
  fireEvent.change(input, { target: { value: "Immediate enter prompt\n" } });
  await act(async () => {
    finishFirstPut({ text: "Immediate enter prompt", revision: 5, attachment_references: [] });
  });

  await waitFor(() => expect(screen.getByTestId("submission-id").textContent).toBe("draft-v1-6"));
  expect(backend.put).toHaveBeenCalledTimes(2);
});

describe("Automatic draft reconciliation", () => {
  it("merges independent edits and refuses overlapping changes", () => {
    expect(reconcileDraftText("hello world", "Hello world", "hello world!")).toBe("Hello world!");
    expect(reconcileDraftText("hello", "hello!", "hello?")).toBeNull();
    expect(reconcileDraftText("hello", "hello!", "hello!")).toBe("hello!");
  });

  it("retains conflicting edits for explicit recovery", async () => {
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    backend.get.mockResolvedValueOnce({ text: "Persisted earlier!", revision: 5, attachment_references: [] });
    backend.put.mockRejectedValueOnce(new ApiError(409, "changed elsewhere"));
    const input = screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "Persisted earlier?" } });
    // Both edits insert at the same boundary and must remain a conflict.
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("conflict"), { timeout: 4000 });
    expect(input.value).toBe("Persisted earlier?");
  });

  it("saves non-overlapping peer and local changes against the new revision", async () => {
    render(<Surface />);
    await waitFor(() => expect(screen.getByTestId("draft-status").textContent).toBe("ready"));
    backend.get.mockResolvedValueOnce({ text: "Persisted earlier!", revision: 5, attachment_references: [] });
    backend.put.mockRejectedValueOnce(new ApiError(409, "changed elsewhere"));
    const input = screen.getByRole("textbox", { name: "Saved draft" }) as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "Saved earlier" } });
    await waitFor(() => expect(backend.put).toHaveBeenCalledWith(
      TARGET, { text: "Saved earlier!", expected_revision: 5, attachment_references: [] },
      expect.objectContaining({ signal: expect.any(Object) }),
    ), { timeout: 5000 });
    await waitFor(() => expect(screen.getByTestId("draft-synced").textContent).toBe("true"));
    expect(input.value).toBe("Saved earlier!");
  });
});
