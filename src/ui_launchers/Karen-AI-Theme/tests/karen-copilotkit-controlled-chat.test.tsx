import React from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const sdk = vi.hoisted(() => ({
  views: [] as Array<Record<string, unknown>>,
  draftWrites: [] as string[],
  initialAttachments: [] as { source_id: string; revision: string }[],
  agent: {
    messages: [] as Array<{ id: string; role: string; content: string }>,
    isRunning: false,
    threadId: "8d3f7a11-bc7a-4caa-bf1d-6932891d42d0",
    addMessage: vi.fn(),
    subscribe: vi.fn(),
  },
  isReady: true,
  draftSynced: true,
  draftStatus: "ready" as "ready" | "conflict" | "unavailable",
  draftFailureStatus: null as number | null,
  runAgent: vi.fn(),
  stopAgent: vi.fn(),
  clearDraft: vi.fn(),
  prepareRevision: vi.fn(),
  prepareAttachment: vi.fn(),
  refreshDraft: vi.fn(),
  readRetryDraft: vi.fn(),
  revisionBoundSubmission: false,
  attachmentDraftSubmission: false,
  post: vi.fn(),
  get: vi.fn(),
  preflight: vi.fn(),
  connection: vi.fn(),
  refreshHistory: vi.fn(),
  recoveryRun: null as null | { runId: string; submissionId: string | null; status: string },
  subscribe: vi.fn(),
  unsubscribe: vi.fn(),
  lifecycle: null as null | {
    onRunStartedEvent: (args: { event: { threadId: string; runId: string } }) => void;
    onRunFinalized: () => void;
    onRunFailed: (failure?: unknown) => void;
  },
  useAgentOptions: [] as Array<Record<string, unknown>>,
}));

vi.mock("@copilotkit/react-core/v2", () => ({
  CopilotChatView: (props: Record<string, unknown>) => {
    sdk.views.push(props);
    // Exercise the same native slot contract rather than hiding all input
    // presentation behind an empty mock. Real SDK layout is covered in e2e.
    const slots = props.input as { addMenuButton?: React.ComponentType<{ disabled?: boolean }>; disclaimer?: React.ComponentType };
    const AddMenu = slots?.addMenuButton;
    const Accessories = slots?.disclaimer;
    return <div data-testid="native-copilot-view">
      {AddMenu && <AddMenu disabled={false} />}
      {Accessories && <Accessories />}
    </div>;
  },
  CopilotChatInput: { Disclaimer: () => <div data-testid="native-copilot-disclaimer" /> },
  useCopilotKit: () => ({
    copilotkit: { runAgent: sdk.runAgent, stopAgent: sdk.stopAgent },
  }),
}));

vi.mock("@/components/chat/KarenComposerFileExplorer", () => ({
  KarenComposerFileExplorer: ({ pluginId, attachmentSubmissionSupported }: { pluginId: string; attachmentSubmissionSupported?: boolean }) =>
    <div data-testid="composer-file-browser" data-submission-supported={String(attachmentSubmissionSupported === true)}>{pluginId}</div>,
}));

vi.mock("@/lib/api", () => ({
  apiClient: {
    post: sdk.post,
    get: (path: string, ...args: unknown[]) => path.endsWith("?view=admission")
      ? sdk.preflight(path, ...args) : path.endsWith("?view=connection")
        ? sdk.connection(path, ...args) : sdk.get(path, ...args),
  },
}));

vi.mock("@/components/chat/KarenLocalDictationCapture", () => ({
  KarenLocalDictationCapture: () => <div data-testid="shared-local-dictation" />,
}));
vi.mock("@/components/chat/KarenBrowserDictationCapture", () => ({
  KarenBrowserDictationCapture: () => <div data-testid="shared-browser-dictation" />,
}));

vi.mock("@/components/chat/copilotkit/useKarenPersistedDraft", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/components/chat/copilotkit/useKarenPersistedDraft")>(),
  useKarenPersistedDraft: () => {
    const [draft, setDraft] = React.useState("");
    const text = React.useRef("");
    const [attachments, updateAttachments] = React.useState(sdk.initialAttachments);
    return {
      draft, attachments, updateAttachments,
      setText: (value: string) => {
        if (value.length > 65536) return;
        sdk.draftWrites.push(value);
        text.current = value;
        setDraft(value);
      },
      readText: () => text.current,
      prepareEmptyDraft: (value: string) => {
        if (sdk.draftStatus !== "ready" || !sdk.draftSynced || text.current !== "" || attachments.length) return false;
        sdk.draftWrites.push(value);
        text.current = value;
        setDraft(value);
        return true;
      },
      status: sdk.draftStatus,
      synced: sdk.draftSynced,
      failureStatus: sdk.draftFailureStatus,
      prepareSubmission: (...args: unknown[]) => sdk.clearDraft(...args),
      prepareRevisionSubmission: (...args: unknown[]) => sdk.prepareRevision(...args),
      prepareAttachmentSubmission: (...args: unknown[]) => sdk.prepareAttachment(...args),
      refreshSubmittedDraft: sdk.refreshDraft,
      readRetainedRetryDraft: sdk.readRetryDraft,
      retry: vi.fn(),
      discardAndReload: vi.fn(),
    };
  },
}));

vi.mock("@/components/chat/copilotkit/KarenCopilotVerifiedHistory", () => ({
  KarenCopilotAssistantSlot: () => null,
  KarenCopilotUserSlot: () => null,
}));

vi.mock("@/components/chat/copilotkit/KarenCopilotHistoryGate", () => {
  return {
    useKarenScopedAgent: () => ({
      agent: sdk.agent, isReady: sdk.isReady, refreshVerifiedHistory: sdk.refreshHistory,
      recoveryRun: sdk.recoveryRun, revisionBoundSubmission: sdk.revisionBoundSubmission,
      attachmentDraftSubmission: sdk.attachmentDraftSubmission,
    }),
  };
});

import { KarenCopilotControlledChat } from "@/components/chat/copilotkit/KarenCopilotControlledChat";

const THREAD = "8d3f7a11-bc7a-4caa-bf1d-6932891d42d0";

beforeEach(() => {
  sdk.views.length = 0;
  sdk.draftWrites.length = 0;
  sdk.initialAttachments = [];
  sdk.useAgentOptions.length = 0;
  sdk.isReady = true;
  sdk.draftSynced = true;
  sdk.draftStatus = "ready";
  sdk.draftFailureStatus = null;
  sdk.agent.isRunning = false;
  sdk.agent.threadId = THREAD;
  sdk.agent.messages = [
    { id: "saved-user", role: "user", content: "Saved question" },
    { id: "saved-assistant", role: "assistant", content: "Saved answer" },
  ];
  sdk.agent.addMessage.mockReset();
  sdk.runAgent.mockReset().mockResolvedValue(undefined);
  sdk.stopAgent.mockReset().mockResolvedValue(undefined);
  sdk.clearDraft.mockReset().mockResolvedValue(true);
  sdk.prepareRevision.mockReset().mockResolvedValue("draft-v1-7");
  sdk.prepareAttachment.mockReset().mockResolvedValue(null);
  sdk.refreshDraft.mockReset().mockResolvedValue(undefined);
  sdk.readRetryDraft.mockReset().mockResolvedValue(null);
  sdk.revisionBoundSubmission = false;
  sdk.attachmentDraftSubmission = false;
  sdk.refreshHistory.mockReset().mockResolvedValue(true);
  sdk.recoveryRun = null;
  sdk.preflight.mockReset().mockImplementation(async (path: string) => ({
    status: "not_admitted", submissionId: path.split("/").at(-2),
  }));
  sdk.connection.mockReset().mockImplementation(async (path: string) => ({
    submissionId: path.split("/").at(-2), binding_source: "not_admitted",
    source_submission_id: null, model_connection_selection: null, connection_check: "not_applicable",
  }));
  sdk.get.mockReset().mockResolvedValue({
    status: "cancelling", cancel_requested: true, cancellation_confirmed: false,
  });
  sdk.post.mockReset().mockResolvedValue({
    status: "cancelling", cancel_requested: true, cancellation_confirmed: false,
  });
  sdk.unsubscribe.mockReset();
  sdk.lifecycle = null;
  sdk.agent.subscribe.mockReset().mockImplementation((callbacks) => {
    sdk.lifecycle = callbacks;
    return { unsubscribe: sdk.unsubscribe };
  });
  vi.stubGlobal("crypto", { randomUUID: () => "2dab411c-640e-4206-909b-6783e32c7da0" });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  Reflect.deleteProperty(navigator, "clipboard");
  vi.restoreAllMocks();
});

function input() {
  const props = sdk.views.at(-1)?.input as Record<string, unknown> | undefined;
  expect(props).toBeDefined();
  return props as {
    onSubmitMessage: (text: string) => void;
    onStop: () => void;
    onChange: (text: string) => void;
    value: string;
  };
}

describe("CK-07E4: SDK-native view with explicitly controlled inference", () => {
  it("binds both speaker-labeled native SDK message slots without recreating messages", () => {
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    const rendered = sdk.views.at(-1);
    expect(rendered?.messages).toBe(sdk.agent.messages);
    const slots = rendered?.messageView as
      | { assistantMessage?: unknown; userMessage?: unknown }
      | undefined;
    expect(typeof slots?.userMessage).toBe("function");
    expect(typeof slots?.assistantMessage).toBe("function");
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
  });

  it("does not start a provider, append a message or overwrite saved history on mount", () => {
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    expect(screen.getByTestId("native-copilot-view")).toBeTruthy();
    expect(screen.getByTestId("karen-copilot-sdk-chat")).toBeTruthy();
    expect(screen.getByTestId("shared-local-dictation")).toBeTruthy();
    expect(screen.getByTestId("shared-browser-dictation")).toBeTruthy();
    // Registration belongs exclusively to KarenCopilotHistoryGate.
    // The controlled chat only consumes its existing scoped agent.
    expect(sdk.useAgentOptions).toHaveLength(0);
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.views.at(-1)?.messages).toEqual(sdk.agent.messages);
    expect(sdk.views.at(-1)?.isRunning).toBe(false);
    expect(sdk.views.at(-1)?.autoScroll).toBe(true);
    expect((sdk.views.at(-1)?.messageView as Record<string, unknown>).assistantMessage)
      .toBeDefined();
  });

  it("never shows a saving claim when the canonical draft is unavailable or conflicting", () => {
    sdk.draftSynced = false;
    sdk.draftStatus = "unavailable";
    sdk.draftFailureStatus = 503;
    const view = render(<KarenCopilotControlledChat conversationId={THREAD} />);
    expect(screen.getByText("Draft not saved")).toBeTruthy();
    expect(screen.getByText(/Draft service is temporarily unavailable/)).toBeTruthy();
    expect(screen.queryByText("Draft changes pending save…")).toBeNull();

    sdk.draftStatus = "conflict";
    sdk.draftFailureStatus = 409;
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD} />);
    expect(screen.getByText("Draft conflict")).toBeTruthy();
    expect(screen.queryByText("Draft changes pending save…")).toBeNull();

    sdk.draftStatus = "ready";
    sdk.draftFailureStatus = null;
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD} />);
    expect(screen.queryByText("Draft not saved")).toBeNull();
    expect(screen.queryByText("Draft conflict")).toBeNull();
    expect(screen.getByText("Draft changes pending save…")).toBeTruthy();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
  });

  it("mounts consumer model controls inside the stable native input slot even without other capabilities", () => {
    const view = render(<KarenCopilotControlledChat conversationId={THREAD}
      modelControls={<button type="button">Model preference</button>} />);
    expect(screen.getByTestId("native-copilot-view").contains(screen.getByRole("button", { name: "Model preference" }))).toBe(true);
    expect(screen.queryByRole("button", { name: "Add to message" })).toBeNull();
    act(() => input().onChange("Preserve current draft"));
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD}
      modelControls={<button type="button">Updated model preference</button>} />);
    expect(screen.getByTestId("native-copilot-view").contains(screen.getByRole("button", { name: "Updated model preference" }))).toBe(true);
    expect(input().value).toBe("Preserve current draft");
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
  });

  it("keeps one native composer with persistent voice, persona, attachment controls and the SDK disclaimer", () => {
    const reference = { source_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", revision: "a".repeat(64) };
    sdk.initialAttachments = [reference];
    const view = render(<KarenCopilotControlledChat conversationId={THREAD}
      personaControls={<button type="button">Persona preference</button>} />);
    const accessories = screen.getByTestId("karen-copilot-composer-accessories");
    const native = screen.getByTestId("native-copilot-view");
    expect(native.contains(accessories)).toBe(true);
    expect(native.contains(screen.getByTestId("native-copilot-disclaimer"))).toBe(true);
    expect(accessories.contains(screen.getByRole("button", { name: "Remove file reference " + reference.source_id }))).toBe(true);
    expect(accessories.contains(screen.getByRole("button", { name: "Persona preference" }))).toBe(true);
    const capture = screen.getByTestId("shared-local-dictation");
    expect(accessories.contains(capture)).toBe(true);
    expect(accessories.contains(screen.getByTestId("shared-browser-dictation"))).toBe(true);
    expect(screen.getAllByTestId("native-copilot-view")).toHaveLength(1);
    act(() => input().onChange("Keep this draft"));
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD}
      personaControls={<button type="button">Updated preference</button>} />);
    expect(screen.getByTestId("shared-local-dictation")).toBe(capture);
    expect(screen.getByText("1 / 12 file references")).toBeTruthy();
    expect(input().value).toBe("Keep this draft");
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
  });

  it("discovers agents only on demand without submitting or losing the draft", async () => {
    sdk.get.mockResolvedValue({ agents: [{ agent_id: "agent-one", name: "Research agent", lifecycle_state: "active", healthy: true }] });
    const navigate = vi.fn();
    render(<KarenCopilotControlledChat conversationId={THREAD} onOpenAgents={navigate} />);
    expect(sdk.get).not.toHaveBeenCalled();
    act(() => input().onChange("Keep this draft"));
    expect(screen.queryByRole("button", { name: "Discover agents" })).toBeNull();
    const add = screen.getByRole("button", { name: "Add to message" });
    expect(screen.getByTestId("native-copilot-view").contains(add)).toBe(true);
    fireEvent.click(add);
    expect(input().value).toBe("Keep this draft");
    expect(sdk.get).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Discover agents" }));
    expect(await screen.findByText("Research agent")).toBeTruthy();
    expect(screen.getByText("Registered and healthy; eligibility unverified")).toBeTruthy();
    expect(sdk.get).toHaveBeenCalledWith("/api/agent-runtime/catalog");
    fireEvent.click(screen.getByRole("button", { name: "Discover agents" }));
    expect(screen.queryByText("Research agent")).toBeNull();
    fireEvent.click(add);
    expect(screen.queryByRole("button", { name: "Discover agents" })).toBeNull();
    expect(input().value).toBe("Keep this draft");
    expect(navigate).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
  });

  it("opens the existing Plugins & Tools workspace only on explicit navigation, dismissing the portal and retaining the draft", () => {
    const navigate = vi.fn();
    const view = render(<KarenCopilotControlledChat conversationId={THREAD} onOpenPlugins={navigate} />);
    expect(screen.queryByRole("button", { name: "Explore plugins & tools" })).toBeNull();
    act(() => input().onChange("Retain the unsent request"));
    fireEvent.click(screen.getByRole("button", { name: "Add to message" }));
    expect(navigate).not.toHaveBeenCalled();
    expect(sdk.get).not.toHaveBeenCalled();
    const entry = () => screen.getByRole("button", { name: "Explore plugins & tools" });
    sdk.agent.isRunning = true;
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD} onOpenPlugins={navigate} />);
    expect((entry() as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(entry());
    expect(navigate).not.toHaveBeenCalled();
    sdk.agent.isRunning = false;
    sdk.draftSynced = false;
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD} onOpenPlugins={navigate} />);
    expect((entry() as HTMLButtonElement).disabled).toBe(true);
    sdk.draftSynced = true;
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD} onOpenPlugins={navigate} />);
    fireEvent.click(entry());
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("karen-composer-capability-menu")).toBeNull();
    expect(input().value).toBe("Retain the unsent request");
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
  });

  it("dismisses native discovery before navigating to the existing Agents workspace", async () => {
    sdk.get.mockResolvedValue({ agents: [] });
    const navigate = vi.fn();
    render(<KarenCopilotControlledChat conversationId={THREAD} onOpenAgents={navigate} />);
    fireEvent.click(screen.getByRole("button", { name: "Add to message" }));
    fireEvent.click(screen.getByRole("button", { name: "Discover agents" }));
    await screen.findByText("No agents were returned.");
    fireEvent.click(screen.getByRole("button", { name: "Open Agents workspace" }));
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("karen-composer-capability-menu")).toBeNull();
    expect(sdk.runAgent).not.toHaveBeenCalled();
  });

  it("prepares only the existing runtime inspection question and requires explicit send", async () => {
    sdk.revisionBoundSubmission = true;
    render(<KarenCopilotControlledChat conversationId={THREAD} allowCapabilityInspection />);
    const question = "What tools do you currently have available?";
    const add = screen.getByRole("button", { name: "Add to message" });
    expect(screen.queryByRole("button", { name: "Inspect Karen's capabilities" })).toBeNull();
    fireEvent.click(add);
    fireEvent.click(screen.getByRole("button", { name: "Inspect Karen's capabilities" }));
    expect(screen.queryByTestId("karen-composer-capability-menu")).toBeNull();
    expect(input().value).toBe(question);
    expect(sdk.draftWrites).toEqual([question]);
    expect(sdk.get).not.toHaveBeenCalled();
    expect(sdk.post).not.toHaveBeenCalled();
    expect(sdk.prepareRevision).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
    fireEvent.click(add);
    expect((screen.getByRole("button", { name: "Inspect Karen's capabilities" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(add);
    act(() => input().onSubmitMessage(question));
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledTimes(1));
    expect(sdk.agent.addMessage).toHaveBeenCalledWith({ id: "draft-v1-7", role: "user", content: question });
    expect(sdk.runAgent).toHaveBeenCalledWith({ agent: sdk.agent });
  });

  it.each(["text", "whitespace", "attachment", "unsynced", "unavailable", "conflict", "busy", "recovery", "wrong-thread", "not-ready"] as const)(
    "refuses capability draft preparation in %s state",
    (state) => {
      if (state === "attachment") sdk.initialAttachments = [{ source_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", revision: "a".repeat(64) }];
      if (state === "unsynced") sdk.draftSynced = false;
      if (state === "unavailable" || state === "conflict") sdk.draftStatus = state;
      if (state === "busy") sdk.agent.isRunning = true;
      if (state === "recovery") sdk.recoveryRun = { runId: "previous-run", submissionId: "previous-turn", status: "interrupted" };
      if (state === "wrong-thread") sdk.agent.threadId = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
      if (state === "not-ready") sdk.isReady = false;
      const view = render(<KarenCopilotControlledChat conversationId={THREAD} allowCapabilityInspection />);
      if (state === "not-ready") {
        // The authenticated history gate withholds the entire SDK input.
        expect(screen.getByRole("status").textContent).toContain("Loading verified conversation and saved draft");
        expect(screen.queryByTestId("native-copilot-view")).toBeNull();
        expect(screen.queryByRole("button", { name: "Add to message" })).toBeNull();
        expect(screen.queryByRole("button", { name: "Inspect Karen's capabilities" })).toBeNull();
        expect(sdk.draftWrites).toEqual([]);
        expect(sdk.agent.addMessage).not.toHaveBeenCalled();
        expect(sdk.runAgent).not.toHaveBeenCalled();
        sdk.isReady = true;
        view.rerender(<KarenCopilotControlledChat conversationId={THREAD} allowCapabilityInspection />);
        fireEvent.click(screen.getByRole("button", { name: "Add to message" }));
        expect((screen.getByRole("button", { name: "Inspect Karen's capabilities" }) as HTMLButtonElement).disabled).toBe(false);
        expect(input().value).toBe("");
        expect(sdk.draftWrites).toEqual([]);
        expect(sdk.runAgent).not.toHaveBeenCalled();
        return;
      }
      if (state === "text" || state === "whitespace") act(() => input().onChange(state === "text" ? "Private draft" : " "));
      const before = input().value;
      const writes = [...sdk.draftWrites];
      fireEvent.click(screen.getByRole("button", { name: "Add to message" }));
      const inspect = screen.getByRole("button", { name: "Inspect Karen's capabilities" }) as HTMLButtonElement;
      expect(inspect.disabled).toBe(true);
      fireEvent.click(inspect);
      expect(input().value).toBe(before);
      expect(sdk.draftWrites).toEqual(writes);
      expect(sdk.agent.addMessage).not.toHaveBeenCalled();
      expect(sdk.runAgent).not.toHaveBeenCalled();
    },
  );

  it("rejects malformed agent evidence without displaying an executable option", async () => {
    sdk.get.mockResolvedValue({ agents: [{ agent_id: "agent-one", name: "Unverified agent", lifecycle_state: "active", healthy: "true" }] });
    render(<KarenCopilotControlledChat conversationId={THREAD} onOpenAgents={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Add to message" }));
    fireEvent.click(screen.getByRole("button", { name: "Discover agents" }));
    expect(await screen.findByText("Agent catalog unavailable.")).toBeTruthy();
    expect(screen.queryByText("Unverified agent")).toBeNull();
    expect(sdk.runAgent).not.toHaveBeenCalled();
  });

  it("keeps an unsent native draft controlled and never starts inference while typing", () => {
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    expect(input().value).toBe("");
    act(() => input().onChange("private unsent draft"));
    expect(input().value).toBe("private unsent draft");
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
  });

  it("refuses an oversized draft without adding a user message", () => {
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => input().onChange("x".repeat(65537)));
    expect(input().value).toBe("");
    expect(screen.getByRole("alert").textContent).toContain("message length");
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
  });

  it("starts a canonical CopilotKit run only after an explicit nonempty composer submission", async () => {
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("  Send this question  ");
      input().onSubmitMessage("  Send this question  ");
    });
    await waitFor(() => expect(sdk.agent.addMessage).toHaveBeenCalledTimes(1));
    expect(sdk.clearDraft).toHaveBeenCalledWith("Send this question");
    expect(sdk.agent.addMessage).toHaveBeenCalledWith({
      id: "2dab411c-640e-4206-909b-6783e32c7da0",
      role: "user",
      content: "Send this question",
    });
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledTimes(1));
    expect(sdk.runAgent).toHaveBeenCalledWith({ agent: sdk.agent });
  });

  it("reports preparation, invocation and saved-draft reconciliation without claiming completion", async () => {
    sdk.revisionBoundSubmission = true;
    let prepared!: (value: string) => void;
    let finished!: () => void;
    let reconciled!: () => void;
    sdk.prepareRevision.mockImplementationOnce(() => new Promise<string>(resolve => { prepared = resolve; }));
    sdk.runAgent.mockImplementationOnce(() => new Promise<void>(resolve => { finished = resolve; }));
    sdk.refreshDraft.mockImplementationOnce(() => new Promise<void>(resolve => { reconciled = resolve; }));
    const view = render(<KarenCopilotControlledChat conversationId={THREAD} />);
    const status = () => screen.getByTestId("karen-copilot-submission-phase").textContent;
    act(() => {
      input().onChange("Observe the actual submission");
      input().onSubmitMessage("Observe the actual submission");
    });
    expect(status()).toBe("Preparing message…");
    expect(sdk.runAgent).not.toHaveBeenCalled();
    await act(async () => prepared("draft-v1-7"));
    expect(sdk.runAgent).toHaveBeenCalledTimes(1);
    expect(status()).toBe("Waiting for response…");
    sdk.agent.isRunning = true;
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD} />);
    expect(status()).toBe("Response stream active…");
    sdk.agent.isRunning = false;
    await act(async () => finished());
    expect(sdk.refreshDraft).toHaveBeenCalledTimes(1);
    expect(status()).toBe("Checking saved draft…");
    await act(async () => reconciled());
    expect(screen.queryByTestId("karen-copilot-submission-phase")).toBeNull();
  });

  it("allows one first-Enter submission while the draft is still pending sync", async () => {
    sdk.draftSynced = false;
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("A just-typed message");
      input().onSubmitMessage("A just-typed message");
    });
    await waitFor(() => expect(sdk.clearDraft).toHaveBeenCalledWith("A just-typed message"));
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledTimes(1));
    expect(sdk.agent.addMessage).toHaveBeenCalledTimes(1);
  });

  it("ignores CopilotKit optimistic onChange empty string during onSubmitMessage dispatch", async () => {
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("Who am I?");
      input().onSubmitMessage("Who am I?");
      // CopilotChatInput send() invokes onChange("") synchronously right after onSubmitMessage
      input().onChange("");
    });
    await waitFor(() => expect(sdk.clearDraft).toHaveBeenCalledWith("Who am I?"));
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledTimes(1));
    expect(sdk.agent.addMessage).toHaveBeenCalledWith(expect.objectContaining({
      role: "user",
      content: "Who am I?",
    }));
    // Empty value was not pushed to draft writes while submit was pending
    expect(sdk.draftWrites).not.toContain("");
  });

  it("rejects rapid duplicate submits until the previous SDK run settles", async () => {
    let resolveRun!: () => void;
    sdk.runAgent.mockImplementationOnce(() => new Promise<void>((resolve) => {
      resolveRun = resolve;
    }));
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("Send once");
      input().onSubmitMessage("Send once");
      input().onSubmitMessage("Send twice");
    });
    await waitFor(() => expect(sdk.agent.addMessage).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledTimes(1));
    await act(async () => resolveRun());
    expect(sdk.runAgent).toHaveBeenCalledTimes(1);
  });

  it("retains an unsent draft and unlocks submit when the SDK append fails synchronously", async () => {
    sdk.agent.addMessage.mockImplementationOnce(() => { throw new Error("private SDK failure"); });
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("Retain my question");
      input().onSubmitMessage("Retain my question");
    });
    await waitFor(() => expect(screen.getByRole("alert").textContent)
      .toContain("unsent draft was retained"));
    expect(input().value).toBe("Retain my question");
    expect(screen.getByRole("alert").textContent).not.toContain("private");
    expect(sdk.runAgent).not.toHaveBeenCalled();
    const retained = screen.getByRole("textbox", { name: "Unsent failed message" }) as HTMLTextAreaElement;
    expect(retained.readOnly).toBe(true);
    expect(retained.value).toBe("Retain my question");

    // No automatic retry while the failed submission remains unresolved.
    act(() => input().onSubmitMessage("Retry after recovery"));
    expect(sdk.agent.addMessage).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("alert").textContent).toContain("before sending another");

    // Explicitly resolving the failed copy unlocks deliberate retries.
    act(() => fireEvent.click(screen.getByRole("button", { name: "Dismiss failed message" })));
    expect(screen.queryByRole("textbox", { name: "Unsent failed message" })).toBeNull();
    act(() => {
      input().onChange("Retry after recovery");
      input().onSubmitMessage("Retry after recovery");
    });
    await waitFor(() => expect(sdk.agent.addMessage).toHaveBeenCalledTimes(2));
    expect(sdk.agent.addMessage).toHaveBeenLastCalledWith(expect.objectContaining({
      role: "user",
      content: "Retry after recovery",
    }));
  });

  it("preserves newer edits and a copyable failed submission when SDK append fails after clear", async () => {
    let confirmClear!: (result: boolean) => void;
    sdk.clearDraft.mockImplementationOnce(() => new Promise<boolean>(resolve => {
      confirmClear = resolve;
    }));
    sdk.agent.addMessage.mockImplementationOnce(() => {
      throw new Error("private SDK append failure");
    });
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("Original unsent message");
      input().onSubmitMessage("Original unsent message");
    });
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    act(() => input().onChange("Newer unsent text"));
    await act(async () => confirmClear(true));
    await waitFor(() => expect(screen.getByTestId("karen-copilot-failed-submission"))
      .toBeTruthy());
    expect(input().value).toBe("Newer unsent text");
    const failedMessage = screen.getByRole("textbox", {
      name: "Unsent failed message",
    }) as HTMLTextAreaElement;
    expect(failedMessage.readOnly).toBe(true);
    expect(failedMessage.value).toBe("Original unsent message");
    expect((screen.getByRole("button", {
      name: "Restore to empty composer",
    }) as HTMLButtonElement).disabled).toBe(true);
    const writesBeforeRejectedSend = [...sdk.draftWrites];
    act(() => {
      input().onSubmitMessage("Newer unsent text");
      input().onChange(""); // Native controlled SDK clear even after rejection.
    });
    expect(input().value).toBe("Newer unsent text");
    expect(sdk.draftWrites).toEqual(writesBeforeRejectedSend);
    expect(sdk.agent.addMessage).toHaveBeenCalledTimes(1);
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).not.toContain("private");
    await act(async () => { await Promise.resolve(); });
    act(() => input().onChange(""));
    expect(input().value).toBe("");
    expect(sdk.draftWrites).toEqual([...writesBeforeRejectedSend, ""]);
    expect(failedMessage.value).toBe("Original unsent message");
  });

  it.each(["conflict", "unavailable"] as const)("preserves text after SDK rejects a send while draft state is %s", async status => {
    sdk.draftStatus = status;
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => input().onChange("Unsent text must survive"));
    const writes = [...sdk.draftWrites];
    act(() => {
      input().onSubmitMessage("Unsent text must survive");
      input().onChange("");
    });
    expect(input().value).toBe("Unsent text must survive");
    expect(sdk.draftWrites).toEqual(writes);
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(sdk.prepareRevision).not.toHaveBeenCalled();
    expect(sdk.prepareAttachment).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
    await act(async () => { await Promise.resolve(); });
    act(() => input().onChange(""));
    expect(input().value).toBe("");
    expect(sdk.draftWrites).toEqual([...writes, ""]);
  });

  it("preserves text after Enter is rejected during an existing SDK run", async () => {
    sdk.agent.isRunning = true;
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => input().onChange("Next unsent question"));
    const writes = [...sdk.draftWrites];
    act(() => {
      input().onSubmitMessage("Next unsent question");
      input().onChange("");
    });
    expect(input().value).toBe("Next unsent question");
    expect(sdk.draftWrites).toEqual(writes);
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(sdk.stopAgent).not.toHaveBeenCalled();
    await act(async () => { await Promise.resolve(); });
    act(() => input().onChange(""));
    expect(input().value).toBe("");
  });

  it("provides explicit copy and accessible status for a failed native SDK submission", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true, value: { writeText },
    });
    sdk.agent.addMessage.mockImplementationOnce(() => { throw new Error("private SDK append"); });
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("A valuable unsent message");
      input().onSubmitMessage("A valuable unsent message");
    });
    await waitFor(() => expect(screen.getByRole("button", {
      name: "Copy failed message",
    })).toBeTruthy());
    await act(async () => fireEvent.click(screen.getByRole("button", {
      name: "Copy failed message",
    })));
    expect(writeText).toHaveBeenCalledWith("A valuable unsent message");
    expect(screen.getByTestId("karen-copilot-copy-feedback").textContent)
      .toContain("copied");
    expect(sdk.runAgent).not.toHaveBeenCalled();
  });

  it("keeps the failed text selectable and reports clipboard permission failure", async () => {
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: vi.fn().mockRejectedValue(new Error("private clipboard denial")) },
    });
    sdk.agent.addMessage.mockImplementationOnce(() => { throw new Error("append rejected"); });
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("Keep this text");
      input().onSubmitMessage("Keep this text");
    });
    await waitFor(() => expect(screen.getByRole("button", {
      name: "Copy failed message",
    })).toBeTruthy());
    await act(async () => fireEvent.click(screen.getByRole("button", {
      name: "Copy failed message",
    })));
    expect(screen.getByTestId("karen-copilot-copy-feedback").textContent)
      .toContain("Select the unsent message");
    expect(screen.getByTestId("karen-copilot-copy-feedback").textContent)
      .not.toContain("private");
    expect((screen.getByRole("textbox", {
      name: "Unsent failed message",
    }) as HTMLTextAreaElement).value).toBe("Keep this text");
  });

  it("uses exact AG-UI run identity to request canonical cancellation before stopping transport", async () => {
    sdk.agent.isRunning = true;
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    expect(sdk.agent.subscribe).toHaveBeenCalledTimes(1);
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: {
      threadId: THREAD, runId: "run-exact",
    } }));
    act(() => input().onStop());
    await waitFor(() => expect(sdk.post).toHaveBeenCalledWith(
      "/api/copilotkit/agent/default/stop/" + THREAD, { runId: "run-exact" },
    ));
    await waitFor(() => expect(sdk.stopAgent).toHaveBeenCalledWith({ agent: sdk.agent }));
    expect(screen.getByTestId("karen-copilot-stop-status").textContent)
      .toContain("confirmation is still pending");
    expect(screen.getByTestId("karen-copilot-stop-status").textContent)
      .not.toContain("confirmed this run was cancelled");
  });

  it("shows confirmed cancellation only when exact backend receipt confirms termination", async () => {
    sdk.post.mockResolvedValueOnce({
      status: "cancelled", cancel_requested: true, cancellation_confirmed: true,
    });
    sdk.agent.isRunning = true;
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: { threadId: THREAD, runId: "run-1" } }));
    act(() => input().onStop());
    await waitFor(() => expect(screen.getByTestId("karen-copilot-stop-status").textContent)
      .toContain("confirmed this run was cancelled"));
    expect(sdk.stopAgent).toHaveBeenCalledTimes(1);
  });

  it("refuses thread-only or foreign-run stop without calling SDK or backend", () => {
    sdk.agent.isRunning = true;
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => input().onStop());
    expect(sdk.post).not.toHaveBeenCalled();
    expect(sdk.stopAgent).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toContain("exact active run");
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: {
      threadId: "a7d4ed43-2c3a-4d91-afc4-82e5e4811c56", runId: "foreign",
    } }));
    act(() => input().onStop());
    expect(sdk.post).not.toHaveBeenCalled();
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: {
      threadId: THREAD, runId: "invalid space",
    } }));
    act(() => input().onStop());
    expect(sdk.post).not.toHaveBeenCalled();
  });

  it("does not call SDK stop or claim cancellation when the backend request fails", async () => {
    sdk.post.mockRejectedValueOnce(new Error("private service failure"));
    sdk.agent.isRunning = true;
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: { threadId: THREAD, runId: "run-1" } }));
    act(() => input().onStop());
    await waitFor(() => expect(screen.getByRole("alert").textContent)
      .toContain("could not verify the cancellation request"));
    expect(screen.getByRole("alert").textContent).not.toContain("private");
    expect(sdk.stopAgent).not.toHaveBeenCalled();
    expect(screen.queryByTestId("karen-copilot-stop-request-pending")).toBeNull();
    expect(screen.queryByTestId("karen-copilot-stop-status")).toBeNull();
  });

  it("does not turn an unverified backend payload into a cancellation receipt", async () => {
    sdk.post.mockResolvedValueOnce({ status: "cancelled", cancellation_confirmed: true });
    sdk.agent.isRunning = true;
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: { threadId: THREAD, runId: "run-1" } }));
    act(() => input().onStop());
    await waitFor(() => expect(screen.getByRole("alert").textContent)
      .toContain("could not verify"));
    expect(sdk.stopAgent).not.toHaveBeenCalled();
    expect(screen.queryByTestId("karen-copilot-stop-status")).toBeNull();
  });

  it("coalesces repeated stop clicks while canonical cancellation is pending", async () => {
    let finish!: (receipt: unknown) => void;
    sdk.post.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    sdk.agent.isRunning = true;
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: { threadId: THREAD, runId: "run-1" } }));
    act(() => { input().onStop(); input().onStop(); });
    expect(sdk.post).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("karen-copilot-stop-request-pending").textContent)
      .toContain("Waiting for backend acknowledgement");
    expect(screen.queryByTestId("karen-copilot-stop-status")).toBeNull();
    expect(sdk.stopAgent).not.toHaveBeenCalled();
    await act(async () => finish({
      status: "cancelling", cancel_requested: true, cancellation_confirmed: false,
    }));
    expect(screen.queryByTestId("karen-copilot-stop-request-pending")).toBeNull();
    expect(screen.getByTestId("karen-copilot-stop-status").textContent)
      .toContain("confirmation is still pending");
    expect(sdk.stopAgent).toHaveBeenCalledTimes(1);
  });

  it("keeps the canonical stop receipt when the SDK run finalizes before HTTP acknowledgement", async () => {
    let finish!: (value: unknown) => void;
    sdk.post.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    sdk.agent.isRunning = true;
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({
      event: { threadId: THREAD, runId: "run-finalizing" },
    }));
    act(() => input().onStop());
    expect(sdk.post).toHaveBeenCalledTimes(1);
    // Stream completion is not a backend cancellation receipt.
    act(() => sdk.lifecycle?.onRunFinalized());
    sdk.agent.isRunning = false;
    await act(async () => finish({
      status: "cancelling", cancel_requested: true, cancellation_confirmed: false,
    }));
    expect(screen.getByTestId("karen-copilot-stop-status").textContent)
      .toContain("confirmation is still pending");
    expect(screen.getByRole("button", { name: "Check cancellation status" }))
      .toBeTruthy();
    expect(sdk.stopAgent).not.toHaveBeenCalled();
  });

  it("preserves terminal evidence after SDK failure while rejecting a new run's stale result", async () => {
    let finish!: (value: unknown) => void;
    sdk.post.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    sdk.agent.isRunning = true;
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({
      event: { threadId: THREAD, runId: "run-failed" },
    }));
    act(() => input().onStop());
    act(() => sdk.lifecycle?.onRunFailed());
    sdk.agent.isRunning = false;
    await act(async () => finish({
      status: "cancelled", cancel_requested: true, cancellation_confirmed: true,
    }));
    expect(screen.getByTestId("karen-copilot-stop-status").textContent)
      .toContain("confirmed this run was cancelled");
    expect(sdk.stopAgent).not.toHaveBeenCalled();
    act(() => sdk.lifecycle?.onRunStartedEvent({
      event: { threadId: THREAD, runId: "run-next" },
    }));
    expect(screen.queryByTestId("karen-copilot-stop-status")).toBeNull();
  });

  it("does not apply a late cancellation receipt to another run", async () => {
    let finish!: (receipt: unknown) => void;
    sdk.post.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    sdk.agent.isRunning = true;
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: { threadId: THREAD, runId: "run-old" } }));
    act(() => input().onStop());
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: { threadId: THREAD, runId: "run-new" } }));
    await act(async () => finish({
      status: "cancelled", cancel_requested: true, cancellation_confirmed: true,
    }));
    expect(screen.queryByTestId("karen-copilot-stop-status")).toBeNull();
    expect(sdk.stopAgent).not.toHaveBeenCalled();
  });

  it("checks backend status read-only and only confirms a persisted terminal cancellation", async () => {
    sdk.agent.isRunning = true;
    sdk.get.mockResolvedValueOnce({
      status: "cancelled", cancel_requested: true, cancellation_confirmed: true,
    });
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: { threadId: THREAD, runId: "run-1" } }));
    act(() => input().onStop());
    await waitFor(() => expect(screen.getByRole("button", {
      name: "Check cancellation status",
    })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Check cancellation status" }));
    await waitFor(() => expect(sdk.get).toHaveBeenCalledWith(
      "/api/copilotkit/agent/default/runs/" + THREAD + "/run-1/status",
    ));
    await waitFor(() => expect(screen.getByTestId("karen-copilot-stop-status").textContent)
      .toContain("confirmed this run was cancelled"));
    expect(screen.queryByRole("button", { name: "Check cancellation status" })).toBeNull();
    expect(sdk.post).toHaveBeenCalledTimes(1);
  });

  it("keeps pending stop pending until read-only backend confirms its terminal status", async () => {
    sdk.agent.isRunning = true;
    sdk.get.mockResolvedValueOnce({
      status: "cancelling", cancel_requested: true, cancellation_confirmed: false,
    });
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: { threadId: THREAD, runId: "run-1" } }));
    act(() => input().onStop());
    await waitFor(() => expect(screen.getByRole("button", { name: "Check cancellation status" })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Check cancellation status" }));
    await waitFor(() => expect(sdk.get).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId("karen-copilot-stop-status").textContent)
      .toContain("confirmation is still pending");
    expect(sdk.post).toHaveBeenCalledTimes(1);
  });

  it.each([
    { status: "running", cancel_requested: false, cancellation_confirmed: false },
    { status: "cancelling", cancel_requested: false, cancellation_confirmed: false },
  ])("never labels a marker-free $status as an accepted pending stop", async (state) => {
    sdk.agent.isRunning = true;
    sdk.get.mockResolvedValueOnce(state);
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({
      event: { threadId: THREAD, runId: "run-markerless" },
    }));
    act(() => input().onStop());
    const check = await screen.findByRole("button", {
      name: "Check cancellation status",
    });
    fireEvent.click(check);
    await waitFor(() => expect(screen.getByRole("alert").textContent)
      .toContain("could not verify the run"));
    expect(screen.getByTestId("karen-copilot-stop-status").textContent)
      .toContain("No confirmed stop is available");
    expect(screen.getByTestId("karen-copilot-stop-status").textContent)
      .not.toContain("confirmation is still pending");
    expect(screen.getByRole("button", { name: "Check cancellation status" }))
      .toBeTruthy();
    expect(sdk.post).toHaveBeenCalledTimes(1);
    expect(sdk.get).toHaveBeenCalledTimes(1);
  });

  it("rejects forged terminal claims and preserves the ability to check again", async () => {
    sdk.agent.isRunning = true;
    sdk.get.mockResolvedValueOnce({
      status: "completed", cancel_requested: false, cancellation_confirmed: true,
    });
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: { threadId: THREAD, runId: "run-1" } }));
    act(() => input().onStop());
    await waitFor(() => expect(screen.getByRole("button", { name: "Check cancellation status" })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Check cancellation status" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent)
      .toContain("could not verify the run"));
    expect(screen.getByTestId("karen-copilot-stop-status").textContent)
      .not.toContain("confirmed this run");
    expect(screen.getByRole("button", { name: "Check cancellation status" })).toBeTruthy();
  });

  it("distinguishes completed execution from a requested but unconfirmed stop", async () => {
    sdk.agent.isRunning = true;
    sdk.get.mockResolvedValueOnce({
      status: "completed", cancel_requested: false, cancellation_confirmed: false,
    });
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: { threadId: THREAD, runId: "run-1" } }));
    act(() => input().onStop());
    await waitFor(() => expect(screen.getByRole("button", { name: "Check cancellation status" })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Check cancellation status" }));
    await waitFor(() => expect(screen.getByTestId("karen-copilot-stop-status").textContent)
      .toContain("ended without a confirmed stop"));
    expect(screen.queryByRole("button", { name: "Check cancellation status" })).toBeNull();
  });

  it("discards late status from an older run after a new RUN_STARTED", async () => {
    let finish!: (result: unknown) => void;
    sdk.agent.isRunning = true;
    sdk.get.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: { threadId: THREAD, runId: "run-old" } }));
    act(() => input().onStop());
    await waitFor(() => expect(screen.getByRole("button", { name: "Check cancellation status" })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Check cancellation status" }));
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: { threadId: THREAD, runId: "run-new" } }));
    await act(async () => finish({
      status: "cancelled", cancel_requested: true, cancellation_confirmed: true,
    }));
    expect(screen.queryByTestId("karen-copilot-stop-status")).toBeNull();
  });

  it("reports local transport failure without downgrading canonical accepted cancellation", async () => {
    sdk.agent.isRunning = true;
    sdk.stopAgent.mockRejectedValueOnce(new Error("private cancellation error"));
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: { threadId: THREAD, runId: "run-exact" } }));
    act(() => input().onStop());
    await waitFor(() => expect(screen.getByRole("alert").textContent)
      .toContain("local streaming could not stop"));
    expect(screen.getByRole("alert").textContent).not.toContain("private");
    expect(screen.getByTestId("karen-copilot-stop-status").textContent)
      .toContain("confirmation is still pending");
  });

  it("blocks inference until canonical draft clearance is confirmed", async () => {
    sdk.clearDraft.mockResolvedValueOnce(false);
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("Do not send without saved-clear receipt");
      input().onSubmitMessage("Do not send without saved-clear receipt");
    });
    await waitFor(() => expect(screen.getByRole("alert").textContent)
      .toContain("draft could not be safely saved and cleared"));
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
  });

  it("never triggers inference for blank, oversized, running, or foreign-thread input", () => {
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => input().onSubmitMessage("  "));
    act(() => input().onSubmitMessage("x".repeat(65537)));
    sdk.agent.isRunning = true;
    act(() => input().onSubmitMessage("While running"));
    sdk.agent.isRunning = false;
    sdk.agent.threadId = "a7d4ed43-2c3a-4d91-afc4-82e5e4811c56";
    act(() => input().onSubmitMessage("Wrong thread"));
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent)
      .toContain("verified conversation");
  });

  it("does not mount an input or request a run before the agent is ready", () => {
    sdk.isReady = false;
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    expect(screen.getByRole("status").textContent)
      .toContain("Loading verified conversation and saved draft");
    expect(screen.queryByTestId("native-copilot-view")).toBeNull();
    expect(sdk.runAgent).not.toHaveBeenCalled();
  });

  it("keeps a failed follow-up draft-CAS warning visible on unchanged SDK input echo", async () => {
    sdk.clearDraft.mockResolvedValueOnce(false);
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("Follow-up question");
      input().onSubmitMessage("Follow-up question");
    });
    await waitFor(() => expect(screen.getByRole("alert").textContent)
      .toContain("The draft could not be safely saved and cleared"));
    act(() => input().onChange("Follow-up question"));
    expect(screen.getByRole("alert").textContent)
      .toContain("The draft could not be safely saved and cleared");
    expect(sdk.draftWrites).toEqual(["Follow-up question"]);
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
    act(() => input().onChange("Updated follow-up question"));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(sdk.draftWrites).toEqual(["Follow-up question", "Updated follow-up question"]);
  });

  it("does not erase an observed RUN_ERROR when the SDK replays the unchanged composer", () => {
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({
      event: { threadId: THREAD, runId: "failed-run-echo" },
    }));
    act(() => sdk.lifecycle?.onRunFailed());
    expect(screen.getByRole("alert").textContent)
      .toContain("Karen could not verify completion");
    act(() => input().onChange(""));
    expect(screen.getByRole("alert").textContent)
      .toContain("Karen could not verify completion");
    expect(sdk.draftWrites).toHaveLength(0);
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
    act(() => input().onChange("A new user edit"));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(sdk.draftWrites).toEqual(["A new user edit"]);
  });

  it("reports SDK RUN_ERROR before RUN_STARTED without inventing a run ID", async () => {
    sdk.runAgent.mockImplementationOnce(async () => {
      sdk.lifecycle?.onRunFailed();
    });
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("Follow-up message");
      input().onSubmitMessage("Follow-up message");
    });
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByRole("alert").textContent)
      .toContain("Karen could not verify completion"));
    expect(sdk.agent.addMessage).toHaveBeenCalledTimes(1);
    expect(sdk.agent.messages).toHaveLength(2);
    expect(sdk.post).not.toHaveBeenCalled();
    expect(sdk.stopAgent).not.toHaveBeenCalled();
  });

  it("does not attribute unrelated preflight errors to a model run before SDK invocation", async () => {
    sdk.clearDraft.mockImplementationOnce(async () => {
      sdk.lifecycle?.onRunFailed();
      return true;
    });
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("One pending question");
      input().onSubmitMessage("One pending question");
    });
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(sdk.agent.addMessage).toHaveBeenCalledTimes(1);
  });

  it("shows an honest failure when SDK reports RUN_ERROR without rejecting runAgent", () => {
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({
      event: { threadId: THREAD, runId: "real-run-1" },
    }));
    expect(screen.queryByRole("alert")).toBeNull();
    act(() => sdk.lifecycle?.onRunFailed());
    expect(screen.getByRole("alert").textContent).toContain(
      "Karen could not verify completion, and the chat transport did not provide a recognized failure code. Check API readiness, the selected model and verified conversation history before retrying.",
    );
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(sdk.agent.messages).toHaveLength(2);
    act(() => sdk.lifecycle?.onRunStartedEvent({
      event: { threadId: THREAD, runId: "real-run-2" },
    }));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("does not turn a run's pending cancellation into a fabricated model failure", async () => {
    sdk.agent.isRunning = true;
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({
      event: { threadId: THREAD, runId: "stop-run-1" },
    }));
    act(() => input().onStop());
    await waitFor(() => expect(screen.getByTestId("karen-copilot-stop-status").textContent)
      .toContain("confirmation is still pending"));
    act(() => sdk.lifecycle?.onRunFailed());
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByTestId("karen-copilot-stop-status").textContent)
      .toContain("confirmation is still pending");
  });

  it("never re-queues already accepted input as a draft when SDK run fails", async () => {
    sdk.runAgent.mockRejectedValueOnce(new Error("private provider details"));
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("An already queued question");
      input().onSubmitMessage("An already queued question");
    });
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByRole("alert").textContent)
      .toContain("verified conversation history before retrying"));
    expect(sdk.agent.addMessage).toHaveBeenCalledTimes(1);
    expect(sdk.draftWrites).toEqual(["An already queued question"]);
    expect(screen.queryByTestId("karen-copilot-failed-submission")).toBeNull();
    expect(screen.getByRole("alert").textContent).not.toContain("private");
  });

  it("preserves newer composer edits after a rejected run without restoring queued content", async () => {
    let rejectRun!: (reason: Error) => void;
    sdk.runAgent.mockImplementationOnce(() => new Promise<void>((_resolve, reject) => {
      rejectRun = reject;
    }));
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("First queued message");
      input().onSubmitMessage("First queued message");
    });
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledTimes(1));
    act(() => input().onChange("A newer unsent edit"));
    await act(async () => rejectRun(new Error("private runtime detail")));
    expect(input().value).toBe("A newer unsent edit");
    expect(sdk.draftWrites).toEqual(["First queued message", "A newer unsent edit"]);
    expect(screen.getByRole("alert").textContent)
      .toContain("verified conversation history before retrying");
    expect(sdk.agent.addMessage).toHaveBeenCalledTimes(1);
  });

  it("reports a rejected model run but never fabricates an assistant completion", async () => {
    sdk.runAgent.mockRejectedValueOnce(new Error("private provider details"));
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("Hello");
      input().onSubmitMessage("Hello");
    });
    await waitFor(() => expect(screen.getByRole("alert").textContent)
      .toContain("could not verify completion"));
    expect(screen.getByRole("alert").textContent).not.toContain("private");
    expect(sdk.agent.addMessage).toHaveBeenCalledTimes(1);
    expect(sdk.agent.messages).toHaveLength(2);
  });

  it("refuses cancellation for a non-running run even if a stale run ID exists", () => {
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({ event: { threadId: THREAD, runId: "stale" } }));
    act(() => input().onStop());
    expect(sdk.post).not.toHaveBeenCalled();
    expect(sdk.stopAgent).not.toHaveBeenCalled();
  });
});

describe("KCHAT: transparent, governed run diagnostics", () => {
  it("shows a code-specific remedy for a verified AG-UI terminal failure", () => {
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({
      event: { threadId: THREAD, runId: "run-failed-persistence" },
    }));
    act(() => sdk.lifecycle?.onRunFailed({
      event: { code: "CHAT_TRANSCRIPT_PERSISTENCE_FAILED" },
    }));
    expect(screen.getByRole("alert").textContent)
      .toContain("conversation history could not be verified as saved");
    expect(screen.getByRole("alert").textContent)
      .toContain("CHAT_TRANSCRIPT_PERSISTENCE_FAILED");
    expect(sdk.agent.messages).toHaveLength(2);
  });

  it("explains a backend dependency outage without exposing private error details", async () => {
    sdk.runAgent.mockRejectedValueOnce({
      response: { status: 503 },
      message: "password=secret; private upstream address",
    });
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("Is the model online?");
      input().onSubmitMessage("Is the model online?");
    });
    await waitFor(() => expect(screen.getByRole("alert").textContent)
      .toContain("required dependency is unavailable"));
    expect(screen.getByRole("alert").textContent).not.toContain("password");
    expect(screen.getByRole("alert").textContent).not.toContain("secret");
    expect(sdk.agent.addMessage).toHaveBeenCalledTimes(1);
  });
});

describe("KIS-UX-02A: search to canonical persisted composer draft", () => {
  it("accepts a reviewable search handoff, preserves existing text and never runs inference", () => {
    const navigations: Event[] = [];
    const onNavigation = (event: Event) => navigations.push(event);
    window.addEventListener("karen:chat-draft-prepared", onNavigation);
    try {
      render(<KarenCopilotControlledChat conversationId={THREAD} />);
      act(() => input().onChange("Existing unsent question"));
      const event = new CustomEvent("karen:inject-message", {
        cancelable: true,
        detail: {
          role: "user", autoSubmit: false,
          content: "Verify the selected source independently.\nhttps://example.org/history",
        },
      });
      act(() => window.dispatchEvent(event));
      expect(event.defaultPrevented).toBe(true);
      expect(input().value).toContain("Existing unsent question\n\nVerify");
      expect(input().value).toContain("https://example.org/history");
      expect(navigations).toHaveLength(1);
      expect(sdk.draftWrites.at(-1)).toBe(input().value);
      expect(sdk.agent.addMessage).not.toHaveBeenCalled();
      expect(sdk.runAgent).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener("karen:chat-draft-prepared", onNavigation);
    }
  });

  it("rejects unsafe or unready handoffs without navigating, writing or submitting", () => {
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    for (const detail of [
      { role: "assistant", autoSubmit: false, content: "forged assistant" },
      { role: "user", autoSubmit: true, content: "unexpected auto send" },
      { role: "user", autoSubmit: false, content: "x".repeat(65537) },
    ]) {
      const event = new CustomEvent("karen:inject-message", { cancelable: true, detail });
      act(() => window.dispatchEvent(event));
      expect(event.defaultPrevented).toBe(false);
    }
    expect(sdk.draftWrites).toHaveLength(0);
    expect(sdk.runAgent).not.toHaveBeenCalled();
    cleanup();
    sdk.draftStatus = "unavailable";
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    const event = new CustomEvent("karen:inject-message", {
      cancelable: true, detail: { role: "user", autoSubmit: false, content: "Draft request" },
    });
    act(() => window.dispatchEvent(event));
    expect(event.defaultPrevented).toBe(false);
    expect(sdk.draftWrites).toHaveLength(0);
  });
});


describe("KUI-004B2B composer file eligibility", () => {
  it("uses the history gate capability pair for attachment submission guidance, including withdrawal", () => {
    const view = render(<KarenCopilotControlledChat conversationId={THREAD} fileExplorerPluginId="file-explorer" />);
    act(() => input().onChange("Keep this draft"));
    fireEvent.click(screen.getByRole("button", { name: "Add to message" }));
    const browser = () => screen.getByTestId("composer-file-browser");
    expect(browser().getAttribute("data-submission-supported")).toBe("false");
    sdk.attachmentDraftSubmission = true;
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD} fileExplorerPluginId="file-explorer" />);
    expect(browser().getAttribute("data-submission-supported")).toBe("false");
    sdk.revisionBoundSubmission = true;
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD} fileExplorerPluginId="file-explorer" />);
    expect(browser().getAttribute("data-submission-supported")).toBe("true");
    sdk.attachmentDraftSubmission = false;
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD} fileExplorerPluginId="file-explorer" />);
    expect(browser().getAttribute("data-submission-supported")).toBe("false");
    expect(input().value).toBe("Keep this draft");
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
  });

  it("removes the file browser on eligibility revocation without changing the draft or sending", () => {
    const view = render(<KarenCopilotControlledChat conversationId={THREAD} />);
    expect(screen.queryByTestId("composer-file-browser")).toBeNull();
    act(() => input().onChange("Preserve this draft"));
    expect(screen.queryByRole("button", { name: "Add to message" })).toBeNull();
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD} fileExplorerPluginId="file-explorer" />);
    expect(screen.queryByTestId("composer-file-browser")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Add to message" }));
    expect(screen.getByTestId("composer-file-browser").textContent).toBe("file-explorer");
    expect(input().value).toBe("Preserve this draft");
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD} />);
    expect(screen.queryByTestId("composer-file-browser")).toBeNull();
    expect(screen.queryByRole("button", { name: "Add to message" })).toBeNull();
    expect(input().value).toBe("Preserve this draft");
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
  });
});

describe("Attachment-aware controlled composer", () => {
  it("retains attached draft text on the SDK rejected-send clear and allows later manual clearing", async () => {
    const ref = { source_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", revision: "a".repeat(64) };
    sdk.initialAttachments = [ref];
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => input().onChange("Keep this attached draft"));
    const writes = sdk.draftWrites.length;
    act(() => {
      input().onSubmitMessage("Keep this attached draft");
      input().onChange("");
    });
    expect(input().value).toBe("Keep this attached draft");
    expect(sdk.draftWrites).toHaveLength(writes);
    expect(screen.getByText("1 / 12 file references")).toBeTruthy();
    expect(screen.getByText("Sending attached files is not supported yet. Remove the attachments before sending your message.")).toBeTruthy();
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
    await act(async () => { await Promise.resolve(); });
    act(() => input().onChange(""));
    expect(input().value).toBe("");
    expect(screen.getByText("1 / 12 file references")).toBeTruthy();
  });

  it("retains attached draft text when an unresolved run rejects the SDK send", async () => {
    sdk.initialAttachments = [{ source_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", revision: "a".repeat(64) }];
    sdk.recoveryRun = { runId: "previous-run", submissionId: "previous-turn", status: "interrupted" };
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => input().onChange("Keep this pending draft"));
    const writes = sdk.draftWrites.length;
    act(() => {
      input().onSubmitMessage("Keep this pending draft");
      input().onChange("");
    });
    expect(input().value).toBe("Keep this pending draft");
    expect(sdk.draftWrites).toHaveLength(writes);
    expect(screen.getByText("1 / 12 file references")).toBeTruthy();
    expect(screen.getByText("The previous run is unverified. Check its status and saved history before sending another message.")).toBeTruthy();
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
    await act(async () => { await Promise.resolve(); });
    act(() => input().onChange(""));
    expect(input().value).toBe("");
    expect(screen.getByText("1 / 12 file references")).toBeTruthy();
  });

  it("blocks inference with restored references and permits text submission after explicit removal", async () => {
    const ref = { source_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", revision: "a".repeat(64) };
    sdk.initialAttachments = [ref];
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    expect(screen.getByText("1 / 12 file references")).toBeTruthy();
    act(() => input().onSubmitMessage("Do not send attached content"));
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Remove file reference " + ref.source_id }));
    expect(screen.queryByText("1 / 12 file references")).toBeNull();
    act(() => input().onSubmitMessage("Text only"));
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledTimes(1));
  });
});


describe("KUI uncertain finality recovery", () => {
  it("blocks a new send until exact terminal status and verified history are read", async () => {
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => sdk.lifecycle?.onRunStartedEvent({
      event: { threadId: THREAD, runId: "uncertain-run" },
    }));
    act(() => sdk.lifecycle?.onRunFailed({
      event: { code: "CHAT_TRANSCRIPT_FINALITY_UNVERIFIED" },
    }));
    act(() => input().onSubmitMessage("new message"));
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();

    sdk.get.mockResolvedValueOnce({
      status: "interrupted", cancel_requested: false, cancellation_confirmed: false,
    });
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/No verified completion/)).toBeTruthy());
    expect(sdk.refreshHistory).not.toHaveBeenCalled();
    act(() => input().onSubmitMessage("new message"));
    expect(sdk.runAgent).not.toHaveBeenCalled();

    sdk.get.mockResolvedValueOnce({
      status: "completed", cancel_requested: false, cancellation_confirmed: false,
    });
    sdk.refreshHistory.mockResolvedValueOnce(false);
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/saved history could not be verified/)).toBeTruthy());
    expect(sdk.runAgent).not.toHaveBeenCalled();

    sdk.get.mockResolvedValueOnce({
      status: "completed", cancel_requested: false, cancellation_confirmed: false,
    });
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/Run status and saved history were checked/)).toBeTruthy());
    expect(sdk.get).toHaveBeenCalledWith(
      "/api/copilotkit/agent/default/runs/" + THREAD + "/uncertain-run/status",
    );
    expect(sdk.refreshHistory).toHaveBeenCalledTimes(2);
    expect(sdk.runAgent).not.toHaveBeenCalled();
    act(() => input().onSubmitMessage("new message"));
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledTimes(1));
  });

  it("recovers a retained failed draft before queuing an SDK message", async () => {
    sdk.revisionBoundSubmission = true;
    sdk.preflight.mockResolvedValueOnce({
      runId: "original-run", submissionId: "draft-v1-7", status: "failed",
      cancel_requested: false, cancellation_confirmed: false,
    });
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => { input().onChange("Retained question"); input().onSubmitMessage("Retained question"); });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("recorded execution"));
    expect(sdk.preflight).toHaveBeenCalledExactlyOnceWith(
      "/api/copilotkit/agent/default/submissions/" + THREAD + "/draft-v1-7/status?view=admission",
    );
    expect(input().value).toBe("Retained question");
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(sdk.post).not.toHaveBeenCalled();
    sdk.get.mockResolvedValueOnce({
      runId: "original-run", submissionId: "draft-v1-7", status: "failed",
      cancel_requested: false, cancellation_confirmed: false,
    }).mockResolvedValueOnce({ submission_id: "draft-v1-7", eligible: true });
    sdk.readRetryDraft.mockResolvedValue({
      submissionId: "draft-v1-7", text: "Retained question", attachmentReferences: [],
    });
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Prepare failed draft for retry" })).toBeTruthy());
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(sdk.post).not.toHaveBeenCalled();
  });

  it.each([
    undefined,
    { status: "not_admitted", submissionId: "wrong" },
    { status: "not_admitted", submissionId: "draft-v1-7", runId: "unexpected" },
    new Error("HTTP 404"),
    new Error("HTTP 503"),
  ])("blocks unverified preflight evidence without clearing the draft: %j", async (receipt) => {
    sdk.revisionBoundSubmission = true;
    if (receipt instanceof Error) sdk.preflight.mockRejectedValueOnce(receipt);
    else sdk.preflight.mockResolvedValueOnce(receipt);
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => { input().onChange("Retained question"); input().onSubmitMessage("Retained question"); });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("No message was sent"));
    expect(input().value).toBe("Retained question");
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(sdk.clearDraft).not.toHaveBeenCalled();
  });

  it("does not queue a draft changed while the admission observation is pending", async () => {
    sdk.revisionBoundSubmission = true;
    let finish!: (receipt: unknown) => void;
    sdk.preflight.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => { input().onChange("Original question"); input().onSubmitMessage("Original question"); });
    await waitFor(() => expect(sdk.preflight).toHaveBeenCalledTimes(1));
    act(() => { input().onChange("Newer question"); finish({ status: "not_admitted", submissionId: "draft-v1-7" }); });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("changed while checking"));
    expect(input().value).toBe("Newer question");
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
  });

  it.each([
    new Error('HTTP 409: {"detail":"Chat execution has already been admitted"}'),
    { response: { status: 409, data: { detail: "Chat execution has already been admitted" } } },
    { status: 409, payload: { detail: "Chat execution has already been admitted" } },
    { error: { status: 409, payload: { detail: "Chat execution has already been admitted" } } },
  ])("holds a rejected duplicate admission without resending or guessing its run ID", async (failure) => {
    sdk.revisionBoundSubmission = true;
    sdk.runAgent.mockRejectedValueOnce(failure);
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("Original governed question");
      input().onSubmitMessage("Original governed question");
    });
    await waitFor(() => expect(sdk.refreshDraft).toHaveBeenCalledTimes(1));
    expect(screen.getByRole("alert").textContent).toContain("already exists");
    expect(screen.getByRole("button", { name: "Check run status and saved history" })).toBeTruthy();
    expect(input().value).toBe("Original governed question");
    act(() => input().onSubmitMessage("Another question"));
    expect(sdk.runAgent).toHaveBeenCalledTimes(1);
    expect(sdk.agent.addMessage).toHaveBeenCalledTimes(1);
    expect(sdk.prepareRevision).toHaveBeenCalledTimes(1);
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(sdk.get).not.toHaveBeenCalled();
  });

  it("does not recover against the rejected attempt's observed run ID", async () => {
    sdk.runAgent.mockImplementationOnce(async () => {
      sdk.lifecycle?.onRunStartedEvent({ event: { threadId: THREAD, runId: "attempt-id" } });
      sdk.lifecycle?.onRunFailed({
        error: new Error('HTTP 409: {"detail":"Chat execution has already been admitted"}'),
      });
    });
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => input().onSubmitMessage("Original question"));
    await waitFor(() => expect(screen.getByText(/No verified run identity was received/)).toBeTruthy());
    expect(screen.queryByRole("button", { name: "Check run status and saved history" })).toBeNull();
    act(() => input().onSubmitMessage("Another question"));
    expect(sdk.runAgent).toHaveBeenCalledTimes(1);
    expect(sdk.get).not.toHaveBeenCalled();
  });


  it("checks exact governed submission and history without retrying the rejected request", async () => {
    sdk.revisionBoundSubmission = true;
    sdk.runAgent.mockRejectedValueOnce(new Error('HTTP 409: {"detail":"Chat execution has already been admitted"}'));
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("Original governed question");
      input().onSubmitMessage("Original governed question");
    });
    await waitFor(() => expect(sdk.refreshDraft).toHaveBeenCalledTimes(1));
    const path = "/api/copilotkit/agent/default/submissions/" + THREAD + "/draft-v1-7/status";
    const receipt = {
      runId: "original-run", submissionId: "draft-v1-7",
      status: "completed", cancel_requested: false, cancellation_confirmed: false,
    };
    sdk.get.mockResolvedValueOnce({ ...receipt, submissionId: "wrong-turn" });
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/Run status or saved history is unavailable/)).toBeTruthy());
    expect(sdk.refreshHistory).not.toHaveBeenCalled();
    sdk.get.mockResolvedValueOnce({ ...receipt, status: "running" });
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/No verified completion/)).toBeTruthy());
    expect(sdk.refreshHistory).not.toHaveBeenCalled();
    sdk.get.mockResolvedValueOnce(receipt);
    sdk.refreshHistory.mockResolvedValueOnce(false);
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/saved history could not be verified/)).toBeTruthy());
    act(() => {
      input().onSubmitMessage("Another question");
      input().onChange("");
    });
    expect(input().value).toBe("Original governed question");
    expect(sdk.runAgent).toHaveBeenCalledTimes(1);
    sdk.get.mockResolvedValueOnce(receipt);
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/Run status and saved history were checked/)).toBeTruthy());
    expect(sdk.get.mock.calls).toEqual([[path], [path], [path], [path]]);
    expect(sdk.refreshDraft).toHaveBeenCalledTimes(2);
    expect(sdk.refreshHistory).toHaveBeenCalledTimes(2);
    expect(sdk.runAgent).toHaveBeenCalledTimes(1);
    expect(sdk.agent.addMessage).toHaveBeenCalledTimes(1);
    expect(sdk.clearDraft).not.toHaveBeenCalled();
  });

  it("keeps the governed identity when SDK reports a conflicting observed transport", async () => {
    sdk.revisionBoundSubmission = true;
    sdk.runAgent.mockImplementationOnce(async () => {
      sdk.lifecycle?.onRunStartedEvent({ event: { threadId: THREAD, runId: "rejected-attempt" } });
      const failure = new Error('HTTP 409: {"detail":"Chat execution has already been admitted"}');
      sdk.lifecycle?.onRunFailed({ error: failure });
      throw failure;
    });
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => input().onSubmitMessage("Original question"));
    await waitFor(() => expect(sdk.refreshDraft).toHaveBeenCalledTimes(1));
    sdk.get.mockRejectedValueOnce(new Error("Not found"));
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/Run status or saved history is unavailable/)).toBeTruthy());
    expect(sdk.get).toHaveBeenCalledWith(
      "/api/copilotkit/agent/default/submissions/" + THREAD + "/draft-v1-7/status",
    );
    expect(sdk.refreshHistory).not.toHaveBeenCalled();
    expect(sdk.runAgent).toHaveBeenCalledTimes(1);
  });

  it.each([
    new Error('HTTP 409: {"detail":"Saved draft changed before execution admission"}'),
    { status: 409, payload: { detail: "Saved draft changed before execution admission" } },
    { status: 503, payload: { detail: "Chat execution has already been admitted" } },
    { payload: { detail: "Chat execution has already been admitted" } },
  ])("does not classify a different or unverified HTTP failure as duplicate admission", async (failure) => {
    sdk.runAgent.mockRejectedValueOnce(failure);
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => input().onSubmitMessage("Original question"));
    await waitFor(() => expect(screen.getByRole("alert")).toBeTruthy());
    expect(screen.queryByRole("region", { name: "Unverified run recovery" })).toBeNull();
  });

  it("does not invent a run identity or resend after a pre-start uncertainty error", async () => {
    sdk.runAgent.mockRejectedValueOnce({ code: "CHAT_TRANSCRIPT_FINALITY_UNVERIFIED" });
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => input().onSubmitMessage("first message"));
    await waitFor(() => expect(screen.getByText(/No verified run identity was received/)).toBeTruthy());
    act(() => input().onSubmitMessage("second message"));
    expect(sdk.runAgent).toHaveBeenCalledTimes(1);
    expect(sdk.clearDraft).toHaveBeenCalledTimes(1);
    expect(sdk.get).not.toHaveBeenCalled();
  });
});


it("blocks draft clearance and inference for a recovered outstanding run", () => {
  sdk.recoveryRun = { runId: "previous-run", submissionId: "previous-turn", status: "interrupted" };
  render(<KarenCopilotControlledChat conversationId={THREAD} />);
  act(() => input().onSubmitMessage("new message"));
  expect(sdk.clearDraft).not.toHaveBeenCalled();
  expect(sdk.agent.addMessage).not.toHaveBeenCalled();
  expect(sdk.runAgent).not.toHaveBeenCalled();
});


describe("KUI governed revision-bound submission", () => {
  it("uses the saved revision as original user ID and never clears before inference", async () => {
    sdk.revisionBoundSubmission = true;
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("Original governed question");
      input().onSubmitMessage("Original governed question");
    });
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledTimes(1));
    expect(sdk.prepareRevision).toHaveBeenCalledWith("Original governed question");
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).toHaveBeenCalledWith({
      id: "draft-v1-7", role: "user", content: "Original governed question",
    });
    await waitFor(() => expect(sdk.refreshDraft).toHaveBeenCalledTimes(1));
  });

  it("fails closed without an original revision and never falls back to a random ID", async () => {
    sdk.revisionBoundSubmission = true;
    sdk.prepareRevision.mockResolvedValueOnce(null);
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("Unsaved question");
      input().onSubmitMessage("Unsaved question");
    });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("original draft revision"));
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(input().value).toBe("Unsaved question");
  });

  it("rereads the canonical draft after an ambiguous SDK failure without clearing it", async () => {
    sdk.revisionBoundSubmission = true;
    sdk.runAgent.mockRejectedValueOnce(new Error("connection lost"));
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => {
      input().onChange("Original governed question");
      input().onSubmitMessage("Original governed question");
    });
    await waitFor(() => expect(sdk.refreshDraft).toHaveBeenCalledTimes(1));
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(sdk.runAgent).toHaveBeenCalledTimes(1);
    expect(input().value).toBe("Original governed question");
  });
});


it("preserves explicit finality uncertainty when stop and SDK finalization race", async () => {
  let finish!: (receipt: unknown) => void;
  sdk.post.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  sdk.agent.isRunning = true;
  render(<KarenCopilotControlledChat conversationId={THREAD} />);
  act(() => sdk.lifecycle?.onRunStartedEvent({
    event: { threadId: THREAD, runId: "stop-uncertain" },
  }));
  act(() => input().onStop());
  act(() => sdk.lifecycle?.onRunFinalized());
  sdk.agent.isRunning = false;
  act(() => sdk.lifecycle?.onRunFailed({
    event: { code: "CHAT_TRANSCRIPT_FINALITY_UNVERIFIED" },
  }));
  await act(async () => finish({
    status: "cancelling", cancel_requested: true, cancellation_confirmed: false,
  }));
  expect(screen.getByRole("region", { name: "Unverified run recovery" })).toBeTruthy();
  act(() => input().onChange("New unsent text"));
  expect(screen.getByRole("alert").textContent).toContain("final outcome");
  act(() => input().onSubmitMessage("New unsent text"));
  expect(sdk.runAgent).not.toHaveBeenCalled();
  expect(sdk.clearDraft).not.toHaveBeenCalled();
  sdk.get.mockResolvedValueOnce({
    status: "interrupted", cancel_requested: true, cancellation_confirmed: false,
  });
  fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
  await waitFor(() => expect(sdk.get).toHaveBeenCalledWith(
    "/api/copilotkit/agent/default/runs/" + THREAD + "/stop-uncertain/status",
  ));
});


describe("ARM-04 canonical mission draft admission", () => {
  function handoff(content: string) {
    const event = new CustomEvent("karen:inject-message", {
      cancelable: true, detail: { role: "user", autoSubmit: false, content },
    });
    act(() => window.dispatchEvent(event));
    return event.defaultPrevented;
  }

  it("preserves unsent text and attachment references without starting execution", () => {
    sdk.initialAttachments = [{ source_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", revision: "a".repeat(64) }];
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => input().onChange("Existing unsent objective"));
    expect(handoff("Prepare a verified report")).toBe(true);
    expect(input().value).toBe("Existing unsent objective\n\nPrepare a verified report");
    expect(screen.getByText("1 / 12 file references")).toBeTruthy();
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
  });

  it("rejects running, conflicting, mismatched and unmounted receivers", () => {
    const view = render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => input().onChange("Retain this draft"));
    const writes = sdk.draftWrites.length;
    const navigation = vi.fn();
    window.addEventListener("karen:chat-draft-prepared", navigation);
    try {
      sdk.agent.isRunning = true;
      view.rerender(<KarenCopilotControlledChat conversationId={THREAD} />);
      expect(handoff("Busy objective")).toBe(false);
      sdk.agent.isRunning = false;
      sdk.draftStatus = "conflict";
      view.rerender(<KarenCopilotControlledChat conversationId={THREAD} />);
      expect(handoff("Conflicting objective")).toBe(false);
      sdk.draftStatus = "ready";
      sdk.agent.threadId = "another-thread";
      view.rerender(<KarenCopilotControlledChat conversationId={THREAD} />);
      expect(handoff("Wrong conversation")).toBe(false);
      expect(input().value).toBe("Retain this draft");
      view.unmount();
      expect(handoff("No receiver")).toBe(false);
      expect(sdk.draftWrites).toHaveLength(writes);
      expect(navigation).not.toHaveBeenCalled();
      expect(sdk.clearDraft).not.toHaveBeenCalled();
      expect(sdk.runAgent).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener("karen:chat-draft-prepared", navigation);
    }
  });
});



describe("KEXP-042A.6C explicit attachment-bound composer handoff", () => {
  const first = { source_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", revision: "a".repeat(64) };
  const second = { source_id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", revision: "b".repeat(64) };
  const submissionId = "draft-v2-7-" + "e1e0621b3a710eb63db47864a9d9b89ec137ad424320a2f939681831e3e1c23b";
  const snapshot = Object.freeze({
    submissionId,
    attachmentReferences: Object.freeze([Object.freeze({ ...first }), Object.freeze({ ...second })]),
  });
  function enable() {
    sdk.revisionBoundSubmission = true;
    sdk.attachmentDraftSubmission = true;
    sdk.initialAttachments = [{ ...first }, { ...second }];
    sdk.prepareAttachment.mockResolvedValue(snapshot);
  }
  function submitAttached() {
    act(() => {
      input().onChange("Read these documents");
      input().onSubmitMessage("Read these documents");
      input().onChange("");
    });
  }

  it("uses the exact prepared v2 identity and ordered per-run hints, not an optimistic clear", async () => {
    enable();
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    submitAttached();
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledTimes(1));
    expect(sdk.prepareAttachment).toHaveBeenCalledWith("Read these documents", [first, second]);
    expect(sdk.prepareRevision).not.toHaveBeenCalled();
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).toHaveBeenCalledWith({
      id: submissionId, role: "user", content: "Read these documents",
    });
    expect(sdk.runAgent).toHaveBeenCalledWith({
      agent: sdk.agent, forwardedProps: { attachment_references: snapshot.attachmentReferences },
    });
    expect(input().value).toBe("Read these documents");
    await waitFor(() => expect(sdk.refreshDraft).toHaveBeenCalledTimes(1));
  });

  it.each(["legacy", "older-governed"] as const)("denies %s backend without both capabilities", (kind) => {
    enable();
    if (kind === "legacy") sdk.revisionBoundSubmission = false;
    else sdk.attachmentDraftSubmission = false;
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    submitAttached();
    expect(sdk.prepareAttachment).not.toHaveBeenCalled();
    expect(sdk.prepareRevision).not.toHaveBeenCalled();
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(input().value).toBe("Read these documents");
  });

  it("fails closed if snapshot preparation cannot verify the saved draft", async () => {
    enable();
    sdk.prepareAttachment.mockResolvedValueOnce(null);
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    submitAttached();
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("attached draft"));
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(sdk.prepareRevision).not.toHaveBeenCalled();
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(input().value).toBe("Read these documents");
    expect(screen.getByText("2 / 12 file references")).toBeTruthy();
  });

  it.each(["capability", "recovery", "thread", "unmount"] as const)(
    "rejects prepared snapshot after %s changes during preparation", async (change) => {
      enable();
      let finish!: (value: typeof snapshot) => void;
      sdk.prepareAttachment.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
      const view = render(<KarenCopilotControlledChat conversationId={THREAD} />);
      submitAttached();
      expect(sdk.prepareAttachment).toHaveBeenCalledTimes(1);
      if (change === "capability") {
        sdk.attachmentDraftSubmission = false;
        view.rerender(<KarenCopilotControlledChat conversationId={THREAD} />);
      } else if (change === "recovery") {
        sdk.recoveryRun = { runId: "old-run", submissionId: "old-turn", status: "interrupted" };
        view.rerender(<KarenCopilotControlledChat conversationId={THREAD} />);
      } else if (change === "thread") {
        sdk.agent.threadId = "bd1d23c2-bbd7-4d31-987a-cf81025ebafd";
      } else {
        view.unmount();
      }
      await act(async () => { finish(snapshot); });
      expect(sdk.agent.addMessage).not.toHaveBeenCalled();
      expect(sdk.runAgent).not.toHaveBeenCalled();
      expect(sdk.clearDraft).not.toHaveBeenCalled();
    },
  );

  it("does not automatically retry or discard references when SDK execution fails", async () => {
    enable();
    sdk.runAgent.mockRejectedValueOnce(new Error("connection lost"));
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    submitAttached();
    await waitFor(() => expect(sdk.refreshDraft).toHaveBeenCalledTimes(1));
    expect(sdk.runAgent).toHaveBeenCalledTimes(1);
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(input().value).toBe("Read these documents");
    expect(screen.getByText("2 / 12 file references")).toBeTruthy();
  });

  it("does not forward attachment hints on a subsequent explicitly text-only submission", async () => {
    enable();
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    submitAttached();
    await waitFor(() => expect(sdk.refreshDraft).toHaveBeenCalledTimes(1));
    await waitFor(() => expect((screen.getByRole("button", { name: "Remove file reference " + first.source_id }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Remove file reference " + first.source_id }));
    fireEvent.click(screen.getByRole("button", { name: "Remove file reference " + second.source_id }));
    act(() => {
      input().onChange("Text only");
      input().onSubmitMessage("Text only");
    });
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledTimes(2));
    expect(sdk.prepareAttachment).toHaveBeenCalledTimes(1);
    expect(sdk.prepareRevision).toHaveBeenCalledWith("Text only");
    expect(sdk.runAgent).toHaveBeenNthCalledWith(2, { agent: sdk.agent });
    expect(sdk.clearDraft).not.toHaveBeenCalled();
  });
});

describe("KEXP-042A.6D4 exact failed-submission retry preparation", () => {
  const text = "Original governed question";
  const id = "draft-v1-7";
  const snapshot = { submissionId: id, text, attachmentReferences: [] };
  const retryPath = "/api/copilotkit/agent/default/draft-retry/" + THREAD + "/" + id;
  async function offer() {
    sdk.revisionBoundSubmission = true;
    sdk.runAgent.mockRejectedValueOnce(new Error('HTTP 409: {"detail":"Chat execution has already been admitted"}'));
    sdk.readRetryDraft.mockResolvedValue(snapshot);
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => { input().onChange(text); input().onSubmitMessage(text); });
    await waitFor(() => expect(sdk.refreshDraft).toHaveBeenCalledTimes(1));
    sdk.get.mockResolvedValueOnce({
      runId: "original-run", submissionId: id, status: "failed",
      cancel_requested: false, cancellation_confirmed: false,
    }).mockResolvedValueOnce({ submission_id: id, eligible: true });
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Prepare failed draft for retry" })).toBeTruthy());
  }

  it("requires a separate click and exact revision readback; never automatically sends", async () => {
    await offer();
    expect(sdk.get).toHaveBeenLastCalledWith(retryPath);
    expect(sdk.post).not.toHaveBeenCalled();
    act(() => input().onSubmitMessage(text));
    expect(sdk.runAgent).toHaveBeenCalledTimes(1);
    sdk.post.mockResolvedValueOnce({ submission_id: id, revision: 8 });
    fireEvent.click(screen.getByRole("button", { name: "Prepare failed draft for retry" }));
    await waitFor(() => expect(screen.getByText(/Draft prepared and verified/)).toBeTruthy());
    expect(sdk.post).toHaveBeenCalledExactlyOnceWith(retryPath, { submitted_text: text, attachment_references: [] });
    expect(sdk.readRetryDraft).toHaveBeenLastCalledWith("draft-v1-8");
    expect(sdk.runAgent).toHaveBeenCalledTimes(1);
    expect(sdk.agent.addMessage).toHaveBeenCalledTimes(1);
    expect(sdk.clearDraft).not.toHaveBeenCalled();
  });

  it.each(["receipt", "readback", "lost"] as const)("keeps the send hold on uncertain %s", async (fault) => {
    await offer();
    if (fault === "receipt") sdk.post.mockResolvedValueOnce({ submission_id: id, revision: 9 });
    else if (fault === "readback") {
      sdk.post.mockResolvedValueOnce({ submission_id: id, revision: 8 });
      sdk.readRetryDraft.mockResolvedValueOnce(snapshot).mockResolvedValueOnce(null);
    } else sdk.post.mockRejectedValueOnce(new Error("Lost response"));
    fireEvent.click(screen.getByRole("button", { name: "Prepare failed draft for retry" }));
    await waitFor(() => expect(screen.getByText(/Retry preparation could not be verified/)).toBeTruthy());
    act(() => input().onSubmitMessage(text));
    expect(sdk.runAgent).toHaveBeenCalledTimes(1);
    expect(sdk.post).toHaveBeenCalledTimes(1);
    expect(input().value).toBe(text);
  });
});

describe("KEXP-042A.6D5 retained run recovery", () => {
  const text = "Original governed question";
  const id = "draft-v1-7";
  const next = "draft-v1-8";
  const snapshot = { submissionId: id, text, attachmentReferences: [] };
  const receipt = {
    runId: "owned-run", submissionId: id, status: "failed",
    cancel_requested: false, cancellation_confirmed: false,
  };
  const statusPath = "/api/copilotkit/agent/default/submissions/" + THREAD + "/" + id + "/status";

  it("correlates an ordinary governed transport failure to the original submission", async () => {
    sdk.revisionBoundSubmission = true;
    sdk.runAgent.mockRejectedValueOnce(new Error("Connection lost"));
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => { input().onChange(text); input().onSubmitMessage(text); });
    await waitFor(() => expect(screen.getByRole("button", { name: "Check run status and saved history" })).toBeTruthy());
    await waitFor(() => expect(sdk.refreshDraft).toHaveBeenCalledTimes(1));
    act(() => input().onSubmitMessage(text));
    expect(sdk.runAgent).toHaveBeenCalledTimes(1);
    sdk.get.mockResolvedValueOnce(receipt).mockResolvedValueOnce({ submission_id: id, eligible: true });
    sdk.readRetryDraft.mockResolvedValue(snapshot);
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Prepare failed draft for retry" })).toBeTruthy());
    expect(sdk.get).toHaveBeenNthCalledWith(1, statusPath);
    expect(sdk.post).not.toHaveBeenCalled();
  });

  it("discovers an existing exact saved submission without starting a run", async () => {
    sdk.revisionBoundSubmission = true;
    sdk.readRetryDraft.mockResolvedValue(snapshot);
    sdk.get.mockResolvedValueOnce(receipt);
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => input().onChange(text));
    fireEvent.click(screen.getByRole("button", { name: "Check saved draft recovery" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Check run status and saved history" })).toBeTruthy());
    expect(sdk.get).toHaveBeenCalledExactlyOnceWith(statusPath);
    expect(sdk.readRetryDraft).toHaveBeenLastCalledWith(id);
    act(() => input().onSubmitMessage(text));
    expect(sdk.runAgent).not.toHaveBeenCalled();
    expect(sdk.post).not.toHaveBeenCalled();
  });

  it.each(["unavailable", "wrong identity", "changed draft"] as const)(
    "does not invent a recovery identity when %s", async fault => {
      sdk.revisionBoundSubmission = true;
      sdk.readRetryDraft.mockResolvedValue(snapshot);
      if (fault === "unavailable") sdk.get.mockRejectedValueOnce(new Error("Unavailable"));
      else if (fault === "wrong identity") sdk.get.mockResolvedValueOnce({ ...receipt, submissionId: next });
      else {
        sdk.get.mockResolvedValueOnce(receipt);
        sdk.readRetryDraft.mockResolvedValueOnce(snapshot).mockResolvedValueOnce(null);
      }
      render(<KarenCopilotControlledChat conversationId={THREAD} />);
      act(() => input().onChange(text));
      fireEvent.click(screen.getByRole("button", { name: "Check saved draft recovery" }));
      await waitFor(() => expect(screen.getByText(/No existing submission could be verified|saved draft changed during recovery/)).toBeTruthy());
      expect(screen.queryByRole("region", { name: "Unverified run recovery" })).toBeNull();
      expect(sdk.runAgent).not.toHaveBeenCalled();
      expect(sdk.post).not.toHaveBeenCalled();
    },
  );

  it.each(["current", "historical", "wrong revision", "changed readback"] as const)(
    "reconciles lost preparation only with current causal receipt and exact readback (%s)", async fault => {
      sdk.revisionBoundSubmission = true;
      sdk.runAgent.mockRejectedValueOnce(new Error("Connection lost"));
      sdk.readRetryDraft.mockResolvedValue(snapshot);
      render(<KarenCopilotControlledChat conversationId={THREAD} />);
      act(() => { input().onChange(text); input().onSubmitMessage(text); });
      await waitFor(() => expect(sdk.refreshDraft).toHaveBeenCalledTimes(1));
      sdk.get.mockResolvedValueOnce(receipt).mockResolvedValueOnce({ submission_id: id, eligible: true });
      fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
      await waitFor(() => expect(screen.getByRole("button", { name: "Prepare failed draft for retry" })).toBeTruthy());
      sdk.post.mockRejectedValueOnce(new Error("Lost response"));
      fireEvent.click(screen.getByRole("button", { name: "Prepare failed draft for retry" }));
      await waitFor(() => expect(screen.getByText(/Retry preparation could not be verified/)).toBeTruthy());
      const successor = { ...snapshot, submissionId: next };
      sdk.readRetryDraft.mockResolvedValueOnce(null).mockResolvedValueOnce(successor)
        .mockResolvedValueOnce(fault === "changed readback" ? null : successor);
      sdk.get.mockResolvedValueOnce(receipt).mockResolvedValueOnce({
        submission_id: id, eligible: false, prepared_revision: fault === "wrong revision" ? 9 : 8,
        prepared_current: fault !== "historical",
      }).mockRejectedValueOnce(new Error("No attested successor run"));
      fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
      if (fault === "current") {
        await waitFor(() => expect(screen.getByText(/Retry preparation was recovered and verified/)).toBeTruthy());
        expect(screen.queryByRole("region", { name: "Unverified run recovery" })).toBeNull();
      } else {
        await waitFor(() => expect(screen.getByText(/retry receipt is unavailable/)).toBeTruthy());
        act(() => input().onSubmitMessage(text));
        expect(screen.getByRole("region", { name: "Unverified run recovery" })).toBeTruthy();
      }
      expect(sdk.runAgent).toHaveBeenCalledTimes(1);
      expect(sdk.post).toHaveBeenCalledTimes(1);
    },
  );

  it("does not replay a lost retry mutation and discovers a positively attested successor run", async () => {
    sdk.revisionBoundSubmission = true;
    sdk.runAgent.mockRejectedValueOnce(new Error("Connection lost"));
    sdk.readRetryDraft.mockResolvedValue(snapshot);
    render(<KarenCopilotControlledChat conversationId={THREAD} />);
    act(() => { input().onChange(text); input().onSubmitMessage(text); });
    await waitFor(() => expect(sdk.refreshDraft).toHaveBeenCalledTimes(1));
    sdk.get.mockResolvedValueOnce(receipt).mockResolvedValueOnce({ submission_id: id, eligible: true });
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Prepare failed draft for retry" })).toBeTruthy());
    sdk.post.mockRejectedValueOnce(new Error("Lost response"));
    fireEvent.click(screen.getByRole("button", { name: "Prepare failed draft for retry" }));
    await waitFor(() => expect(screen.getByText(/Retry preparation could not be verified/)).toBeTruthy());
    sdk.readRetryDraft.mockResolvedValueOnce(null).mockResolvedValueOnce({ ...snapshot, submissionId: next });
    sdk.get.mockResolvedValueOnce(receipt)
      .mockResolvedValueOnce({ submission_id: id, eligible: false })
      .mockResolvedValueOnce({ ...receipt, runId: "next-run", submissionId: next });
    fireEvent.click(screen.getByRole("button", { name: "Check run status and saved history" }));
    await waitFor(() => expect(screen.getByText(/newer saved submission was verified/)).toBeTruthy());
    expect(sdk.get).toHaveBeenLastCalledWith("/api/copilotkit/agent/default/submissions/" + THREAD + "/" + next + "/status");
    expect(sdk.post).toHaveBeenCalledTimes(1);
    act(() => input().onSubmitMessage(text));
    expect(sdk.runAgent).toHaveBeenCalledTimes(1);
  });
});



describe("immutable per-run connection selection", () => {
  const personal = { scope: "personal" as const, provider: "openai", model: "m1",
    credential_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa" };
  it("sends an explicitly selected personal connection only on a verified draft", async () => {
    sdk.revisionBoundSubmission = true;
    render(<KarenCopilotControlledChat conversationId={THREAD} modelConnection={personal} />);
    act(() => { input().onChange("Hello"); input().onSubmitMessage("Hello"); });
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledTimes(1));
    expect(sdk.runAgent).toHaveBeenCalledWith({ agent: sdk.agent, forwardedProps: {
      preferred_llm_provider: "openai", preferred_model: "m1", model_connection_scope: "personal",
      personal_credential_id: personal.credential_id,
    }});
  });
  it.each(["unavailable", "substituted", "automatic", "malformed", "unbound"])(
    "retains the draft without sending on unsafe recovery (%s)", async outcome => {
      sdk.revisionBoundSubmission = true;
      const chosen = outcome === "automatic" ? null : outcome === "substituted"
        ? { ...personal, credential_id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb" } : personal;
      sdk.connection.mockResolvedValueOnce({
        submissionId: "draft-v1-7", binding_source: outcome === "malformed" ? ["prepared_retry"] : "prepared_retry",
        source_submission_id: "draft-v1-6", model_connection_selection: outcome === "unbound" ? null : personal,
        connection_check: outcome === "unavailable" ? "unavailable" : outcome === "unbound" ? "not_applicable" : "current_consent",
      });
      render(<KarenCopilotControlledChat conversationId={THREAD} modelConnection={chosen} />);
      act(() => { input().onChange("Retained"); input().onSubmitMessage("Retained"); });
      await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("No message was sent"));
      expect(input().value).toBe("Retained");
      expect(sdk.agent.addMessage).not.toHaveBeenCalled();
      expect(sdk.runAgent).not.toHaveBeenCalled();
    },
  );
  it("permits an explicit matching retry without changing the original credential", async () => {
    sdk.revisionBoundSubmission = true;
    sdk.connection.mockResolvedValueOnce({
      submissionId: "draft-v1-7", binding_source: "prepared_retry", source_submission_id: "draft-v1-6",
      model_connection_selection: personal, connection_check: "current_consent",
    });
    render(<KarenCopilotControlledChat conversationId={THREAD} modelConnection={personal} />);
    act(() => { input().onChange("Retry"); input().onSubmitMessage("Retry"); });
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledTimes(1));
    expect(sdk.runAgent.mock.calls[0][0].forwardedProps.personal_credential_id).toBe(personal.credential_id);
  });
  it("does not clear or send a personal request on a non-durable transport", async () => {
    render(<KarenCopilotControlledChat conversationId={THREAD} modelConnection={personal} />);
    act(() => { input().onChange("Hello"); input().onSubmitMessage("Hello"); });
    expect(screen.getByRole("alert").textContent).toContain("verified text-only saved draft");
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
  });
});

describe("workspace connection recovery without draft loss", () => {
  const personal = { scope: "personal" as const, provider: "openai", model: "m1",
    credential_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa" };
  it("blocks an incompatible send before draft preparation and permits an explicit compatible selection", async () => {
    sdk.revisionBoundSubmission = true;
    const view = render(<KarenCopilotControlledChat conversationId={THREAD} modelConnection={personal}
      workspaceRunId="run_approved_17" />);
    act(() => { input().onChange("Retained"); input().onSubmitMessage("Retained"); input().onChange(""); });
    expect(screen.getByRole("alert").textContent).toContain("No message was sent");
    expect(input().value).toBe("Retained");
    expect(sdk.clearDraft).not.toHaveBeenCalled();
    expect(sdk.preflight).not.toHaveBeenCalled();
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD} workspaceRunId="run_approved_17" />);
    expect(input().value).toBe("Retained");
    expect(sdk.runAgent).not.toHaveBeenCalled();
    act(() => input().onSubmitMessage("Retained"));
    await waitFor(() => expect(sdk.runAgent).toHaveBeenCalledExactlyOnceWith({ agent: sdk.agent }));
  });

  it("does not send an old personal selection when a workspace attaches during recovery readback", async () => {
    sdk.revisionBoundSubmission = true;
    let resolveConnection!: (value: unknown) => void;
    sdk.connection.mockImplementationOnce(() => new Promise(resolve => { resolveConnection = resolve; }));
    const view = render(<KarenCopilotControlledChat conversationId={THREAD} modelConnection={personal} />);
    act(() => { input().onChange("Retained"); input().onSubmitMessage("Retained"); });
    await waitFor(() => expect(sdk.connection).toHaveBeenCalledTimes(1));
    view.rerender(<KarenCopilotControlledChat conversationId={THREAD} modelConnection={personal}
      workspaceRunId="run_approved_17" />);
    await act(async () => { resolveConnection({
      submissionId: "draft-v1-7", binding_source: "not_admitted", source_submission_id: null,
      model_connection_selection: null, connection_check: "not_applicable",
    }); });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("No message was sent"));
    expect(input().value).toBe("Retained");
    expect(sdk.agent.addMessage).not.toHaveBeenCalled();
    expect(sdk.runAgent).not.toHaveBeenCalled();
  });
});
