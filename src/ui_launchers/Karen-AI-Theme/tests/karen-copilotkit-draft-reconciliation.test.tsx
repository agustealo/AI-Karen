// @vitest-environment jsdom
import React from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ModelConnection } from "@/lib/chat-model-connection";

/**
 * KUX-08 integrated draft-reconciliation proof.
 *
 * Unlike the unit suite that mocks useKarenPersistedDraft, this suite mounts
 * KarenCopilotControlledChat against the REAL useKarenPersistedDraft hook and
 * an in-memory stateful backend mirroring PostgreSQL conversation_composer_drafts
 * and runtime_chat_runs (CAS revisions, admission checks, draft-retry receipts,
 * connection binding, and real @ag-ui/client onRunErrorEvent semantics).
 */

type DraftRow = {
  text: string;
  revision: number;
  attachment_references: { source_id: string; revision: string }[];
};

type RunRow = {
  runId: string;
  submissionId: string;
  status: "running" | "cancelling" | "cancelled" | "completed" | "failed" | "orphaned" | "interrupted";
  cancel_requested: boolean;
  cancellation_confirmed: boolean;
  model_connection_selection: ModelConnection | null;
  retry_prepared_revision: number | null;
};

const THREAD = "8d3f7a11-bc7a-4caa-bf1d-6932891d42d0";

const { MockApiError, env } = vi.hoisted(() => {
  class MockApiError extends Error {
    status: number;
    details?: unknown;
    constructor(status: number, message: string, details?: unknown) {
      super(message);
      this.name = "ApiError";
      this.status = status;
      this.details = details;
    }
  }
  return {
    MockApiError,
    env: {
      views: [] as Array<Record<string, unknown>>,
      draft: { text: "", revision: 0, attachment_references: [] } as DraftRow,
      runs: new Map<string, RunRow>(),
      agent: {
        messages: [] as Array<{ id: string; role: string; content: string }>,
        isRunning: false,
        threadId: "8d3f7a11-bc7a-4caa-bf1d-6932891d42d0",
        addMessage: vi.fn(),
        subscribe: vi.fn(),
      },
      lifecycle: null as null | {
        onRunStartedEvent?: (args: { event: { threadId: string; runId: string } }) => void;
        onRunErrorEvent?: (args: { event: { type: "RUN_ERROR"; code?: string; message?: string } }) => void;
        onRunFinalized?: () => void;
        onRunFailed?: (failure?: unknown) => void;
      },
      runAgent: vi.fn(),
      stopAgent: vi.fn(),
      refreshHistory: vi.fn(),
      recoveryRun: null as null | { runId: string; submissionId: string | null; status: string },
      getSpy: vi.fn(),
      putSpy: vi.fn(),
      postSpy: vi.fn(),
      failNextDraftGet: null as null | Error,
      failNextAdmissionGet: null as null | Error,
    },
  };
});

function parseRevision(submissionId: string): number | null {
  const m = /^draft-v1-([1-9][0-9]{0,15})$/.exec(submissionId);
  return m ? Number(m[1]) : null;
}

function simulateGet(path: string): Promise<unknown> {
  env.getSpy(path);
  if (path.startsWith(`/api/conversations/${THREAD}/draft`)) {
    if (env.failNextDraftGet) {
      const err = env.failNextDraftGet;
      env.failNextDraftGet = null;
      return Promise.reject(err);
    }
    return Promise.resolve({
      text: env.draft.text,
      revision: env.draft.revision,
      attachment_references: [...env.draft.attachment_references],
    });
  }
  const statusMatch = /^\/api\/copilotkit\/agent\/default\/submissions\/([^/]+)\/([^/]+)\/status(\?view=(admission|connection))?$/.exec(path);
  if (statusMatch) {
    const [, , submissionId, , view] = statusMatch;
    if (view === "admission") {
      if (env.failNextAdmissionGet) {
        const err = env.failNextAdmissionGet;
        env.failNextAdmissionGet = null;
        return Promise.reject(err);
      }
      const row = env.runs.get(submissionId);
      if (!row) {
        return Promise.resolve({ submissionId, status: "not_admitted" });
      }
      return Promise.resolve({
        runId: row.runId,
        submissionId: row.submissionId,
        status: row.status,
        cancel_requested: row.cancel_requested,
        cancellation_confirmed: row.cancellation_confirmed,
      });
    }
    if (view === "connection") {
      const exact = env.runs.get(submissionId);
      if (exact) {
        return Promise.resolve({
          submissionId,
          binding_source: "admitted",
          source_submission_id: submissionId,
          model_connection_selection: exact.model_connection_selection,
          connection_check: exact.model_connection_selection?.scope === "personal" ? "current_consent" : "not_applicable",
        });
      }
      const rev = parseRevision(submissionId);
      if (rev !== null) {
        for (const row of env.runs.values()) {
          if (row.retry_prepared_revision === rev) {
            return Promise.resolve({
              submissionId,
              binding_source: "prepared_retry",
              source_submission_id: row.submissionId,
              model_connection_selection: row.model_connection_selection,
              connection_check: row.model_connection_selection?.scope === "personal" ? "current_consent" : "not_applicable",
            });
          }
        }
      }
      return Promise.resolve({
        submissionId,
        binding_source: "not_admitted",
        source_submission_id: null,
        model_connection_selection: null,
        connection_check: "not_applicable",
      });
    }
    // Default /status view: honest 404 when not admitted
    const row = env.runs.get(submissionId);
    if (!row) {
      return Promise.reject(new MockApiError(404, "Chat run unavailable"));
    }
    return Promise.resolve({
      runId: row.runId,
      submissionId: row.submissionId,
      status: row.status,
      cancel_requested: row.cancel_requested,
      cancellation_confirmed: row.cancellation_confirmed,
    });
  }
  const retryMatch = /^\/api\/copilotkit\/agent\/default\/draft-retry\/([^/]+)\/([^/]+)$/.exec(path);
  if (retryMatch) {
    const [, , submissionId] = retryMatch;
    const row = env.runs.get(submissionId);
    const rev = parseRevision(submissionId);
    if (!row || rev === null || !["failed", "cancelled"].includes(row.status)) {
      return Promise.resolve({
        submission_id: submissionId,
        eligible: false,
        prepared_revision: null,
        prepared_current: false,
      });
    }
    const prepared = row.retry_prepared_revision;
    const expectedDraftRev = prepared ?? rev;
    const successorId = `draft-v1-${rev + 1}`;
    const hasSuccessor = env.runs.has(successorId);
    const draftMatches = env.draft.revision === expectedDraftRev &&
      env.draft.text.trim().length > 0 &&
      (prepared === null || !hasSuccessor);
    return Promise.resolve({
      submission_id: submissionId,
      eligible: prepared === null && draftMatches,
      prepared_revision: prepared,
      prepared_current: prepared !== null && draftMatches,
    });
  }
  return Promise.reject(new MockApiError(404, `Unhandled GET ${path}`));
}

function simulatePut(path: string, payload: unknown): Promise<unknown> {
  env.putSpy(path, payload);
  if (path === `/api/conversations/${THREAD}/draft`) {
    const req = payload as { text: string; expected_revision: number; attachment_references: { source_id: string; revision: string }[] };
    if (req.expected_revision !== env.draft.revision) {
      return Promise.reject(new MockApiError(409, "Draft changed in another window; reload first"));
    }
    env.draft = {
      text: req.text,
      revision: env.draft.revision + 1,
      attachment_references: [...req.attachment_references],
    };
    return Promise.resolve({ ...env.draft });
  }
  return Promise.reject(new MockApiError(404, `Unhandled PUT ${path}`));
}

function simulatePost(path: string, payload: unknown): Promise<unknown> {
  env.postSpy(path, payload);
  const retryMatch = /^\/api\/copilotkit\/agent\/default\/draft-retry\/([^/]+)\/([^/]+)$/.exec(path);
  if (retryMatch) {
    const [, , submissionId] = retryMatch;
    const req = payload as { submitted_text: string; attachment_references: unknown[] };
    const row = env.runs.get(submissionId);
    const rev = parseRevision(submissionId);
    if (!row || rev === null || !["failed", "cancelled"].includes(row.status) ||
        row.retry_prepared_revision !== null || env.draft.revision !== rev ||
        env.draft.text.trim() !== req.submitted_text.trim()) {
      return Promise.reject(new MockApiError(409, "Draft retry is no longer eligible"));
    }
    const nextRev = rev + 1;
    env.draft = { ...env.draft, revision: nextRev };
    row.retry_prepared_revision = nextRev;
    return Promise.resolve({ submission_id: submissionId, revision: nextRev });
  }
  return Promise.reject(new MockApiError(404, `Unhandled POST ${path}`));
}

vi.mock("@copilotkit/react-core/v2", () => ({
  CopilotChatView: (props: Record<string, unknown>) => {
    env.views.push(props);
    const slots = props.input as {
      value?: string;
      onChange?: (value: string) => void;
      onSubmitMessage?: (value: string) => void;
      addMenuButton?: React.ComponentType<{ disabled?: boolean }>;
      disclaimer?: React.ComponentType;
    };
    const AddMenu = slots?.addMenuButton;
    const Accessories = slots?.disclaimer;
    return (
      <div data-testid="native-copilot-view">
        <textarea
          aria-label="Chat composer"
          value={slots?.value ?? ""}
          onChange={(e) => slots?.onChange?.(e.target.value)}
        />
        <button
          type="button"
          onClick={() => {
            const trimmed = (slots?.value ?? "").trim();
            if (!trimmed) return;
            // Exact @copilotkit/react-core@1.79.1 CopilotChatInput.send() sequence
            slots?.onSubmitMessage?.(trimmed);
            slots?.onChange?.("");
          }}
        >
          Send
        </button>
        {AddMenu && <AddMenu disabled={false} />}
        {Accessories && <Accessories />}
      </div>
    );
  },
  CopilotChatInput: { Disclaimer: () => <div data-testid="native-copilot-disclaimer" /> },
  useCopilotKit: () => ({
    copilotkit: { runAgent: env.runAgent, stopAgent: env.stopAgent },
  }),
}));

vi.mock("@/lib/api", () => ({
  ApiError: MockApiError,
  apiClient: {
    get: (path: string) => simulateGet(path),
    put: (path: string, payload: unknown) => simulatePut(path, payload),
    post: (path: string, payload: unknown) => simulatePost(path, payload),
  },
}));

vi.mock("@/components/chat/KarenComposerFileExplorer", () => ({
  KarenComposerFileExplorer: () => null,
}));
vi.mock("@/components/chat/KarenLocalDictationCapture", () => ({
  KarenLocalDictationCapture: () => null,
}));
vi.mock("@/components/chat/KarenBrowserDictationCapture", () => ({
  KarenBrowserDictationCapture: () => null,
}));
vi.mock("@/components/chat/copilotkit/KarenCopilotVerifiedHistory", () => ({
  KarenCopilotAssistantSlot: () => null,
  KarenCopilotUserSlot: () => null,
}));
vi.mock("@/components/chat/copilotkit/KarenCopilotHistoryGate", () => ({
  useKarenScopedAgent: () => ({
    agent: env.agent,
    isReady: true,
    refreshVerifiedHistory: env.refreshHistory,
    recoveryRun: env.recoveryRun,
    revisionBoundSubmission: true,
    attachmentDraftSubmission: false,
  }),
}));

import { KarenCopilotControlledChat } from "@/components/chat/copilotkit/KarenCopilotControlledChat";

const MODEL_A: ModelConnection = {
  scope: "shared",
  provider: "hermes_proxy",
  model: "deepseek/deepseek-v4.1-flash",
  credential_id: null,
};

const MODEL_B: ModelConnection = {
  scope: "shared",
  provider: "ollama-local",
  model: "qwen2.5-coder:1.5b",
  credential_id: null,
};

function composer(): HTMLTextAreaElement {
  return screen.getByRole("textbox", { name: "Chat composer" }) as HTMLTextAreaElement;
}

function sendButton(): HTMLButtonElement {
  return screen.getByRole("button", { name: "Send" }) as HTMLButtonElement;
}

beforeEach(() => {
  env.views.length = 0;
  env.draft = { text: "", revision: 0, attachment_references: [] };
  env.runs.clear();
  env.agent.messages = [];
  env.agent.isRunning = false;
  env.agent.threadId = THREAD;
  env.agent.addMessage.mockReset().mockImplementation((msg: { id: string; role: string; content: string }) => {
    env.agent.messages = [...env.agent.messages, msg];
  });
  env.lifecycle = null;
  env.agent.subscribe.mockReset().mockImplementation((callbacks) => {
    env.lifecycle = callbacks;
    return { unsubscribe: vi.fn() };
  });
  env.runAgent.mockReset();
  env.stopAgent.mockReset().mockResolvedValue(undefined);
  env.refreshHistory.mockReset().mockResolvedValue(true);
  env.recoveryRun = null;
  env.getSpy.mockReset();
  env.putSpy.mockReset();
  env.postSpy.mockReset();
  env.failNextDraftGet = null;
  env.failNextAdmissionGet = null;
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("KUX-08 end-to-end draft reconciliation with real persisted draft hook", () => {
  it("engages finality hold on real @ag-ui/client SSE RUN_ERROR and submits newly prepared identity on retry", async () => {
    let runCounter = 0;
    env.runAgent.mockImplementation(async () => {
      runCounter += 1;
      const lastMsg = env.agent.messages.at(-1)!;
      const runId = `run-${runCounter}`;
      if (runCounter === 1) {
        // Backend admits draft-v1-1, starts streaming, then fails via SSE RUN_ERROR.
        // Real @ag-ui/client fires onRunErrorEvent + onRunFinalized and resolves runAgent().
        env.runs.set(lastMsg.id, {
          runId,
          submissionId: lastMsg.id,
          status: "failed",
          cancel_requested: false,
          cancellation_confirmed: false,
          model_connection_selection: null,
          retry_prepared_revision: null,
        });
        env.lifecycle?.onRunStartedEvent?.({ event: { threadId: THREAD, runId } });
        env.lifecycle?.onRunErrorEvent?.({
          event: { type: "RUN_ERROR", code: "CHAT_GENERATION_FAILED", message: "Provider failed" },
        });
        env.lifecycle?.onRunFinalized?.();
        return { result: undefined, newMessages: [] };
      }
      // Second run (draft-v1-2) succeeds and atomically retires draft to revision 3.
      env.runs.set(lastMsg.id, {
        runId,
        submissionId: lastMsg.id,
        status: "completed",
        cancel_requested: false,
        cancellation_confirmed: false,
        model_connection_selection: null,
        retry_prepared_revision: null,
      });
      env.draft = { text: "", revision: env.draft.revision + 1, attachment_references: [] };
      env.lifecycle?.onRunStartedEvent?.({ event: { threadId: THREAD, runId } });
      env.lifecycle?.onRunFinalized?.();
      return { result: undefined, newMessages: [] };
    });

    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    await waitFor(() => expect(composer()).toBeTruthy());

    fireEvent.change(composer(), { target: { value: "Summarize today's Jamaica news" } });
    fireEvent.click(sendButton());

    // Must immediately surface RUN_ERROR diagnostic and engage finality hold (not silently swallow!).
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("CHAT_GENERATION_FAILED"));
    expect(screen.getByRole("region", { name: "Unverified run recovery" })).toBeTruthy();
    expect(composer().value).toBe("Summarize today's Jamaica news");
    expect(env.agent.addMessage).toHaveBeenNthCalledWith(1, {
      id: "draft-v1-1",
      role: "user",
      content: "Summarize today's Jamaica news",
    });

    // Duplicate send while held must be rejected without calling runAgent.
    fireEvent.click(sendButton());
    expect(env.runAgent).toHaveBeenCalledTimes(1);

    // Check run status -> offer retry -> prepare retry (advances revision 1 -> 2, zero inference).
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Prepare failed draft for retry" })).toBeTruthy());
    expect(env.runAgent).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "Prepare failed draft for retry" }));
    await waitFor(() => expect(screen.getByText(/Draft prepared and verified/)).toBeTruthy());
    expect(env.draft.revision).toBe(2);
    expect(env.runAgent).toHaveBeenCalledTimes(1);

    // Explicit Send must clear stale retry feedback and use the NEW identity draft-v1-2.
    fireEvent.click(sendButton());
    await waitFor(() => expect(env.runAgent).toHaveBeenCalledTimes(2));
    expect(env.agent.addMessage).toHaveBeenNthCalledWith(2, {
      id: "draft-v1-2",
      role: "user",
      content: "Summarize today's Jamaica news",
    });
    expect(screen.queryByText(/Draft prepared and verified/)).toBeNull();
    await waitFor(() => expect(composer().value).toBe(""));
    expect(env.draft.revision).toBe(3);
  });

  it.each(["failed", "cancelled"] as const)(
    "breaks the KUX-07 recorded-execution loop after reload for a %s run and sends under the new revision",
    async (terminalStatus) => {
      env.draft = { text: "Saved prompt before reload", revision: 7, attachment_references: [] };
      env.runs.set("draft-v1-7", {
        runId: "prior-run-7",
        submissionId: "draft-v1-7",
        status: terminalStatus,
        cancel_requested: terminalStatus === "cancelled",
        cancellation_confirmed: terminalStatus === "cancelled",
        model_connection_selection: null,
        retry_prepared_revision: null,
      });
      env.runAgent.mockImplementation(async () => {
        const lastMsg = env.agent.messages.at(-1)!;
        expect(lastMsg.id).toBe("draft-v1-8");
        env.runs.set(lastMsg.id, {
          runId: "retry-run-8",
          submissionId: lastMsg.id,
          status: "completed",
          cancel_requested: false,
          cancellation_confirmed: false,
          model_connection_selection: null,
          retry_prepared_revision: null,
        });
        env.draft = { text: "", revision: 9, attachment_references: [] };
        env.lifecycle?.onRunStartedEvent?.({ event: { threadId: THREAD, runId: "retry-run-8" } });
        env.lifecycle?.onRunFinalized?.();
        return { result: undefined, newMessages: [] };
      });

      render(<KarenCopilotControlledChat conversationId={THREAD} />);
      await waitFor(() => expect(composer().value).toBe("Saved prompt before reload"));

      // Step 1: Send blocked by recorded execution on draft-v1-7.
      fireEvent.click(sendButton());
      await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("recorded execution"));
      expect(env.runAgent).not.toHaveBeenCalled();

      // Step 2: Check status -> Prepare failed draft for retry.
      fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
      await waitFor(() => expect(screen.getByRole("button", { name: "Prepare failed draft for retry" })).toBeTruthy());
      fireEvent.click(screen.getByRole("button", { name: "Prepare failed draft for retry" }));
      await waitFor(() => expect(screen.getByText(/Draft prepared and verified/)).toBeTruthy());
      expect(env.runAgent).not.toHaveBeenCalled();

      // Step 3: Send succeeds with draft-v1-8, does NOT loop back to recorded execution banner!
      fireEvent.click(sendButton());
      await waitFor(() => expect(env.runAgent).toHaveBeenCalledTimes(1));
      expect(screen.queryByRole("alert")).toBeNull();
      expect(screen.queryByText(/Draft prepared and verified/)).toBeNull();
      await waitFor(() => expect(composer().value).toBe(""));
    },
  );

  it("clears an unretired consumed draft via CAS when status confirms completed and history is restored", async () => {
    env.draft = { text: "Already completed question", revision: 5, attachment_references: [] };
    env.runs.set("draft-v1-5", {
      runId: "completed-run-5",
      submissionId: "draft-v1-5",
      status: "completed",
      cancel_requested: false,
      cancellation_confirmed: false,
      model_connection_selection: null,
      retry_prepared_revision: null,
    });

    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    await waitFor(() => expect(composer().value).toBe("Already completed question"));

    fireEvent.click(sendButton());
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("recorded execution"));

    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/Run status and saved history were checked/)).toBeTruthy());
    expect(env.refreshHistory).toHaveBeenCalledTimes(1);
    expect(composer().value).toBe("");
    expect(env.draft).toEqual({ text: "", revision: 6, attachment_references: [] });
    expect(env.putSpy).toHaveBeenCalledWith(`/api/conversations/${THREAD}/draft`, {
      text: "",
      expected_revision: 5,
      attachment_references: [],
    });
    expect(screen.queryByRole("region", { name: "Unverified run recovery" })).toBeNull();
  });

  it("keeps sending blocked if draft verification fails transiently during completed-run reconciliation", async () => {
    env.draft = { text: "Already completed question", revision: 5, attachment_references: [] };
    env.runs.set("draft-v1-5", {
      runId: "completed-run-5",
      submissionId: "draft-v1-5",
      status: "completed",
      cancel_requested: false,
      cancellation_confirmed: false,
      model_connection_selection: null,
      retry_prepared_revision: null,
    });

    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    await waitFor(() => expect(composer().value).toBe("Already completed question"));

    fireEvent.click(sendButton());
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("recorded execution"));

    env.failNextDraftGet = new MockApiError(503, "Draft storage unavailable");
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/saved draft could not be verified/)).toBeTruthy());
    expect(screen.getByRole("region", { name: "Unverified run recovery" })).toBeTruthy();
    expect(env.putSpy).not.toHaveBeenCalled();
  });

  it("recovers from a pre-admission failure using attested not_admitted absence without auto-resending", async () => {
    env.runAgent.mockImplementationOnce(async () => {
      // Simulate proxy 503 BEFORE backend admitted draft-v1-1 into runtime_chat_runs.
      const err = new MockApiError(503, "Service unavailable");
      env.lifecycle?.onRunFailed?.({ error: err });
      env.lifecycle?.onRunFinalized?.();
      return { result: undefined, newMessages: [] };
    }).mockImplementationOnce(async () => {
      const lastMsg = env.agent.messages.at(-1)!;
      env.runs.set(lastMsg.id, {
        runId: "admitted-run-1",
        submissionId: lastMsg.id,
        status: "completed",
        cancel_requested: false,
        cancellation_confirmed: false,
        model_connection_selection: null,
        retry_prepared_revision: null,
      });
      env.draft = { text: "", revision: 2, attachment_references: [] };
      env.lifecycle?.onRunStartedEvent?.({ event: { threadId: THREAD, runId: "admitted-run-1" } });
      env.lifecycle?.onRunFinalized?.();
      return { result: undefined, newMessages: [] };
    });

    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    await waitFor(() => expect(composer()).toBeTruthy());

    fireEvent.change(composer(), { target: { value: "Pre-admission test" } });
    fireEvent.click(sendButton());
    await waitFor(() => expect(screen.getByRole("region", { name: "Unverified run recovery" })).toBeTruthy());
    expect(env.runs.size).toBe(0);

    // Clicking Check must NOT permanently deadlock on /status 404 when ?view=admission attests not_admitted.
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/No execution was admitted/)).toBeTruthy());
    expect(screen.queryByRole("region", { name: "Unverified run recovery" })).toBeNull();
    // Never auto-resends!
    expect(env.runAgent).toHaveBeenCalledTimes(1);
    expect(composer().value).toBe("Pre-admission test");

    // Manual Send now succeeds cleanly using draft-v1-1.
    fireEvent.click(sendButton());
    await waitFor(() => expect(env.runAgent).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(composer().value).toBe(""));
  });

  it("keeps hold locked if ?view=admission also fails after /status 404 (fail closed)", async () => {
    env.runAgent.mockImplementationOnce(async () => {
      env.lifecycle?.onRunFailed?.({ error: new MockApiError(503, "Unavailable") });
      env.lifecycle?.onRunFinalized?.();
      return { result: undefined, newMessages: [] };
    });

    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    await waitFor(() => expect(composer()).toBeTruthy());
    fireEvent.change(composer(), { target: { value: "Fail closed test" } });
    fireEvent.click(sendButton());
    await waitFor(() => expect(screen.getByRole("region", { name: "Unverified run recovery" })).toBeTruthy());

    env.failNextAdmissionGet = new MockApiError(503, "Ledger unreachable");
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/Run status or saved history is unavailable/)).toBeTruthy());
    expect(screen.getByRole("region", { name: "Unverified run recovery" })).toBeTruthy();
  });

  it.each(["running", "cancelling", "interrupted", "orphaned"] as const)(
    "preserves hold and draft without retrying when recorded run is %s",
    async (nonTerminalStatus) => {
      env.draft = { text: "Active or uncertain prompt", revision: 4, attachment_references: [] };
      env.runs.set("draft-v1-4", {
        runId: "run-4",
        submissionId: "draft-v1-4",
        status: nonTerminalStatus,
        cancel_requested: nonTerminalStatus === "cancelling",
        cancellation_confirmed: false,
        model_connection_selection: null,
        retry_prepared_revision: null,
      });

      render(<KarenCopilotControlledChat conversationId={THREAD} />);
      await waitFor(() => expect(composer().value).toBe("Active or uncertain prompt"));

      fireEvent.click(sendButton());
      await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("recorded execution"));

      fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
      await waitFor(() => expect(screen.getByText(/No verified completion/)).toBeTruthy());
      if (nonTerminalStatus === "running" || nonTerminalStatus === "cancelling") {
        expect(screen.getByText(/still in progress/i)).toBeTruthy();
      }
      expect(screen.getByRole("region", { name: "Unverified run recovery" })).toBeTruthy();
      expect(screen.queryByRole("button", { name: "Prepare failed draft for retry" })).toBeNull();
      expect(composer().value).toBe("Active or uncertain prompt");
      expect(env.runAgent).not.toHaveBeenCalled();
    },
  );

  it("reconciles cleanly without deadlock when user edits a failed draft to a newer revision", async () => {
    env.draft = { text: "Original failed text", revision: 7, attachment_references: [] };
    env.runs.set("draft-v1-7", {
      runId: "failed-run-7",
      submissionId: "draft-v1-7",
      status: "failed",
      cancel_requested: false,
      cancellation_confirmed: false,
      model_connection_selection: null,
      retry_prepared_revision: null,
    });

    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    await waitFor(() => expect(composer().value).toBe("Original failed text"));

    fireEvent.click(sendButton());
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("recorded execution"));

    // User edits the draft while held; autosave advances server revision 7 -> 8.
    fireEvent.change(composer(), { target: { value: "Edited fresh prompt" } });
    await waitFor(() => expect(env.draft.revision).toBe(8), { timeout: 2500 });

    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/moved to a newer revision/i)).toBeTruthy());
    expect(screen.queryByRole("region", { name: "Unverified run recovery" })).toBeNull();
    expect(composer().value).toBe("Edited fresh prompt");
    expect(env.runAgent).not.toHaveBeenCalled();

    // Subsequent Send uses draft-v1-8 cleanly.
    env.runAgent.mockImplementationOnce(async () => {
      const lastMsg = env.agent.messages.at(-1)!;
      expect(lastMsg.id).toBe("draft-v1-8");
      env.draft = { text: "", revision: 9, attachment_references: [] };
      return { result: undefined, newMessages: [] };
    });
    fireEvent.click(sendButton());
    await waitFor(() => expect(env.runAgent).toHaveBeenCalledTimes(1));
  });

  it("enforces original connection binding for prepared retry and allows cross-model continuation on fresh turns", async () => {
    env.draft = { text: "Failed on Model A", revision: 5, attachment_references: [] };
    env.runs.set("draft-v1-5", {
      runId: "model-a-run-5",
      submissionId: "draft-v1-5",
      status: "failed",
      cancel_requested: false,
      cancellation_confirmed: false,
      model_connection_selection: MODEL_A,
      retry_prepared_revision: null,
    });
    env.runAgent.mockImplementation(async (args: { forwardedProps?: Record<string, unknown> }) => {
      const lastMsg = env.agent.messages.at(-1)!;
      env.runs.set(lastMsg.id, {
        runId: `run-${lastMsg.id}`,
        submissionId: lastMsg.id,
        status: "completed",
        cancel_requested: false,
        cancellation_confirmed: false,
        model_connection_selection: args.forwardedProps?.preferred_llm_provider === MODEL_B.provider ? MODEL_B : MODEL_A,
        retry_prepared_revision: null,
      });
      env.draft = { text: "", revision: env.draft.revision + 1, attachment_references: [] };
      env.lifecycle?.onRunStartedEvent?.({ event: { threadId: THREAD, runId: `run-${lastMsg.id}` } });
      env.lifecycle?.onRunFinalized?.();
      return { result: undefined, newMessages: [] };
    });

    const view = render(<KarenCopilotControlledChat conversationId={THREAD} modelConnection={MODEL_A} />);
    await waitFor(() => expect(composer().value).toBe("Failed on Model A"));

    // Recover and prepare retry (draft-v1-5 -> draft-v1-6 bound to MODEL_A).
    fireEvent.click(sendButton());
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("recorded execution"));
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Prepare failed draft for retry" })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Prepare failed draft for retry" }));
    await waitFor(() => expect(screen.getByText(/Draft prepared and verified/)).toBeTruthy());

    // Switching to MODEL_B before sending prepared retry must block honestly with original connection label.
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD} modelConnection={MODEL_B} />);
    fireEvent.click(sendButton());
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Select the original retry connection: hermes_proxy / deepseek/deepseek-v4.1-flash"));
    expect(env.runAgent).not.toHaveBeenCalled();

    // Selecting MODEL_A sends draft-v1-6 and retires the draft to revision 7.
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD} modelConnection={MODEL_A} />);
    fireEvent.click(sendButton());
    await waitFor(() => expect(env.runAgent).toHaveBeenCalledTimes(1));
    expect(env.agent.addMessage).toHaveBeenLastCalledWith({
      id: "draft-v1-6",
      role: "user",
      content: "Failed on Model A",
    });
    await waitFor(() => expect(composer().value).toBe(""));
    expect(env.draft.revision).toBe(7);

    // Cross-model continuation: switch to MODEL_B and send a fresh follow-up (draft-v1-8).
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD} modelConnection={MODEL_B} />);
    fireEvent.change(composer(), { target: { value: "Continue on local model" } });
    fireEvent.click(sendButton());
    await waitFor(() => expect(env.runAgent).toHaveBeenCalledTimes(2));
    expect(env.agent.addMessage).toHaveBeenLastCalledWith({
      id: "draft-v1-8",
      role: "user",
      content: "Continue on local model",
    });
    expect(env.runAgent).toHaveBeenLastCalledWith({
      agent: env.agent,
      forwardedProps: {
        preferred_llm_provider: MODEL_B.provider,
        preferred_model: MODEL_B.model,
        model_connection_scope: "shared",
      },
    });
    await waitFor(() => expect(composer().value).toBe(""));
  });

  it("handles repeated SSE RUN_ERROR on a prepared retry without stale feedback or identity reuse", async () => {
    env.draft = { text: "Retry twice prompt", revision: 7, attachment_references: [] };
    env.runs.set("draft-v1-7", {
      runId: "failed-run-7",
      submissionId: "draft-v1-7",
      status: "failed",
      cancel_requested: false,
      cancellation_confirmed: false,
      model_connection_selection: null,
      retry_prepared_revision: null,
    });
    let attempt = 0;
    env.runAgent.mockImplementation(async () => {
      attempt += 1;
      const lastMsg = env.agent.messages.at(-1)!;
      if (attempt === 1) {
        expect(lastMsg.id).toBe("draft-v1-8");
        env.runs.set("draft-v1-8", {
          runId: "failed-run-8",
          submissionId: "draft-v1-8",
          status: "failed",
          cancel_requested: false,
          cancellation_confirmed: false,
          model_connection_selection: null,
          retry_prepared_revision: null,
        });
        env.lifecycle?.onRunStartedEvent?.({ event: { threadId: THREAD, runId: "failed-run-8" } });
        env.lifecycle?.onRunErrorEvent?.({
          event: { type: "RUN_ERROR", code: "CHAT_EXECUTION_DEADLINE_EXCEEDED", message: "Deadline" },
        });
        // Subsequent generic transport failure must not overwrite the specific RUN_ERROR diagnostic.
        env.lifecycle?.onRunFailed?.({ error: new Error("stream closed") });
        env.lifecycle?.onRunFinalized?.();
        return { result: undefined, newMessages: [] };
      }
      expect(lastMsg.id).toBe("draft-v1-9");
      env.runs.set("draft-v1-9", {
        runId: "ok-run-9",
        submissionId: "draft-v1-9",
        status: "completed",
        cancel_requested: false,
        cancellation_confirmed: false,
        model_connection_selection: null,
        retry_prepared_revision: null,
      });
      env.draft = { text: "", revision: 10, attachment_references: [] };
      env.lifecycle?.onRunStartedEvent?.({ event: { threadId: THREAD, runId: "ok-run-9" } });
      env.lifecycle?.onRunFinalized?.();
      return { result: undefined, newMessages: [] };
    });

    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    await waitFor(() => expect(composer().value).toBe("Retry twice prompt"));

    // Prepare draft-v1-7 -> draft-v1-8 and send -> fails via SSE RUN_ERROR.
    fireEvent.click(sendButton());
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("recorded execution"));
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Prepare failed draft for retry" })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Prepare failed draft for retry" }));
    await waitFor(() => expect(screen.getByText(/Draft prepared and verified/)).toBeTruthy());

    fireEvent.click(sendButton());
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("CHAT_EXECUTION_DEADLINE_EXCEEDED"));
    expect(screen.queryByText(/Draft prepared and verified/)).toBeNull();
    expect(screen.getByRole("region", { name: "Unverified run recovery" })).toBeTruthy();

    // Prepare draft-v1-8 -> draft-v1-9 and send -> succeeds.
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Prepare failed draft for retry" })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Prepare failed draft for retry" }));
    await waitFor(() => expect(screen.getByText(/Draft prepared and verified/)).toBeTruthy());
    expect(env.draft.revision).toBe(9);

    fireEvent.click(sendButton());
    await waitFor(() => expect(env.runAgent).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(composer().value).toBe(""));
    expect(env.draft.revision).toBe(10);
  });

  it("recovers causal retry preparation performed in another tab without local retryAttempt state", async () => {
    env.draft = { text: "Shared failed prompt", revision: 7, attachment_references: [] };
    env.runs.set("draft-v1-7", {
      runId: "failed-run-7",
      submissionId: "draft-v1-7",
      status: "failed",
      cancel_requested: false,
      cancellation_confirmed: false,
      model_connection_selection: null,
      retry_prepared_revision: null,
    });

    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    await waitFor(() => expect(composer().value).toBe("Shared failed prompt"));

    fireEvent.click(sendButton());
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("recorded execution"));

    // Another tab prepares retry on the server (revision 7 -> 8, retry_prepared_revision = 8).
    env.draft = { text: "Shared failed prompt", revision: 8, attachment_references: [] };
    env.runs.get("draft-v1-7")!.retry_prepared_revision = 8;

    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/Retry preparation was recovered and verified/)).toBeTruthy());
    expect(screen.queryByRole("region", { name: "Unverified run recovery" })).toBeNull();
    expect(env.runAgent).not.toHaveBeenCalled();

    // Manual Send submits under draft-v1-8 cleanly.
    env.runAgent.mockImplementationOnce(async () => {
      expect(env.agent.messages.at(-1)?.id).toBe("draft-v1-8");
      env.draft = { text: "", revision: 9, attachment_references: [] };
      return { result: undefined, newMessages: [] };
    });
    fireEvent.click(sendButton());
    await waitFor(() => expect(env.runAgent).toHaveBeenCalledTimes(1));
  });

  it("releases hold cleanly when user clears a failed draft to empty before checking status", async () => {
    env.draft = { text: "Abandoned failed prompt", revision: 7, attachment_references: [] };
    env.runs.set("draft-v1-7", {
      runId: "failed-run-7",
      submissionId: "draft-v1-7",
      status: "failed",
      cancel_requested: false,
      cancellation_confirmed: false,
      model_connection_selection: null,
      retry_prepared_revision: null,
    });

    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    await waitFor(() => expect(composer().value).toBe("Abandoned failed prompt"));

    fireEvent.click(sendButton());
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("recorded execution"));

    fireEvent.change(composer(), { target: { value: "" } });
    await waitFor(() => expect(env.draft.revision).toBe(8), { timeout: 2500 });

    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/Run status and saved history were checked/)).toBeTruthy());
    expect(screen.queryByRole("region", { name: "Unverified run recovery" })).toBeNull();
    expect(composer().value).toBe("");
  });

  it("does not clear a newer draft revision when reconciling an earlier completed run", async () => {
    env.draft = { text: "First prompt", revision: 5, attachment_references: [] };
    env.runs.set("draft-v1-5", {
      runId: "completed-run-5",
      submissionId: "draft-v1-5",
      status: "completed",
      cancel_requested: false,
      cancellation_confirmed: false,
      model_connection_selection: null,
      retry_prepared_revision: null,
    });

    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    await waitFor(() => expect(composer().value).toBe("First prompt"));

    fireEvent.click(sendButton());
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("recorded execution"));

    // Server already holds a newer user edit at revision 6.
    env.draft = { text: "Follow-up prompt already drafted", revision: 6, attachment_references: [] };

    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/Run status and saved history were checked/)).toBeTruthy());
    expect(composer().value).toBe("Follow-up prompt already drafted");
    expect(env.draft.revision).toBe(6);
    expect(env.putSpy).not.toHaveBeenCalled();
  });
});
