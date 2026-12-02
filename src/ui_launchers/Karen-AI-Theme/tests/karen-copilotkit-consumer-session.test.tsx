import React from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const state = vi.hoisted(() => ({
  currentSession: null as null | { id: string; title: string; isArchived?: boolean },
  workspaceRunId: null as string | null,
  strictInitialSession: false,
  sessions: [] as Array<{ id: string; title: string; updatedAt?: Date; messageCount?: number; isArchived?: boolean }>,
  totalSessionCount: 0,
  hasMoreSessions: false,
  isLoadingMoreSessions: false,
  sessionsListError: null as string | null,
  isLoadingSessions: false,
  error: null as string | null,
  createNewSession: vi.fn(),
  loadSession: vi.fn(),
  refreshSessions: vi.fn(),
  loadMoreSessions: vi.fn(),
  get: vi.fn(),
  search: vi.fn(),
  patch: vi.fn(),
  put: vi.fn(),
  del: vi.fn(),
  scopeCurrent: true,
  updateSessionTitle: vi.fn(),
  archiveSession: vi.fn(),
  deleteSession: vi.fn(),
  deleteSessionWithOutcome: vi.fn(),
  mounts: [] as string[],
  modelProps: [] as Array<{preferredProvider: string | null; preferredModel: string | null; workspaceRunId: string | null}>,
  onModelChange: null as null | ((value: {provider: string; model: string} | null) => void),
  onBusyChange: null as null | ((busy: boolean) => void),
  onStartNewConversation: undefined as undefined | (() => Promise<void>),
}));

vi.mock("@/lib/useAuth", () => ({
  useAuth: () => ({ user: { tenant_id: "tenant-a", user_id: "user-a" }, isAuthenticated: true }),
}));
vi.mock("@/lib/api", () => ({
  apiClient: { get: state.get, post: state.search, patch: state.patch, put: state.put, delete: state.del },
  captureApiPrincipalScope: () => state.scopeCurrent ? { tenant_id: "tenant-a", user_id: "user-a", revision: 1 } : null,
  isCurrentApiPrincipalScope: () => state.scopeCurrent,
}));

vi.mock("@/components/chat/SessionProvider", () => ({
  useSession: () => ({
    currentSession: state.currentSession,
    workspaceRunId: state.workspaceRunId,
    strictInitialSession: state.strictInitialSession,
    sessions: state.sessions,
    totalSessionCount: state.totalSessionCount,
    hasMoreSessions: state.hasMoreSessions,
    isLoadingMoreSessions: state.isLoadingMoreSessions,
    sessionsListError: state.sessionsListError,
    isLoadingSessions: state.isLoadingSessions,
    error: state.error,
    createNewSession: state.createNewSession,
    loadSession: state.loadSession,
    refreshSessions: state.refreshSessions,
    loadMoreSessions: state.loadMoreSessions,
    updateSessionTitle: state.updateSessionTitle,
    archiveSession: state.archiveSession,
    deleteSession: state.deleteSession,
    deleteSessionWithOutcome: state.deleteSessionWithOutcome,
  }),
}));

vi.mock("@/components/chat/KarenComposerRuntimeCatalog", () => ({
  KarenComposerRuntimeCatalog: ({
    onSelectionChange, onOpenProviders,
  }: {
    onSelectionChange: (selection: { provider: string; model: string } | null) => void;
    onOpenProviders?: () => void;
  }) => (
    <>
      <button type="button" onClick={() => {
        state.onModelChange = onSelectionChange;
        onSelectionChange({ provider: "local", model: "selected-model" });
      }}>Choose available model</button>
      {onOpenProviders && <button type="button" onClick={onOpenProviders}>Configure providers</button>}
    </>
  ),
}));

vi.mock("@/components/chat/copilotkit/KarenCopilotChat", () => ({
  KarenCopilotChat: ({ conversationId, preferredProvider, preferredModel, workspaceRunId, onBusyChange, onStartNewConversation, modelControls }: { conversationId: string; preferredProvider: string | null; preferredModel: string | null; workspaceRunId: string | null; onBusyChange: (busy: boolean) => void; onStartNewConversation?: () => Promise<void>; modelControls?: React.ReactNode }) => {
    state.mounts.push(conversationId);
    state.modelProps.push({ preferredProvider, preferredModel, workspaceRunId });
    state.onBusyChange = onBusyChange;
    state.onStartNewConversation = onStartNewConversation;
    return <>{modelControls}<div data-testid="owned-copilot-chat">{conversationId}</div></>;
  },
}));

import { KarenCopilotConsumerChat } from "@/components/chat/copilotkit/KarenCopilotConsumerChat";

const FIRST = "8d3f7a11-bc7a-4caa-bf1d-6932891d42d0";
const SECOND = "7aaebd2c-1b53-4f55-9e34-2c4593b477c5";
const searchHit = (id: string, title: string, excerpt = title) => ({
  conversation_id: id, title, excerpt, match_kind: "title",
  updated_at: "2026-11-28T12:00:00.123456", message_id: null,
});

beforeEach(() => {
  state.currentSession = null;
  state.workspaceRunId = null;
  state.strictInitialSession = false;
  state.sessions = [];
  state.totalSessionCount = 0;
  state.hasMoreSessions = false;
  state.isLoadingMoreSessions = false;
  state.sessionsListError = null;
  state.isLoadingSessions = false;
  state.error = null;
  state.mounts.length = 0;
  state.modelProps.length = 0;
  state.onModelChange = null;
  state.onBusyChange = null;
  state.onStartNewConversation = undefined;
  state.createNewSession.mockReset().mockResolvedValue(undefined);
  state.loadSession.mockReset().mockResolvedValue(true);
  state.refreshSessions.mockReset().mockResolvedValue(true);
  state.loadMoreSessions.mockReset().mockResolvedValue(true);
  state.get.mockReset().mockResolvedValue({
    schema_version: "recall_summary_v1",
    conversation_id: FIRST,
    title: "Project Alpha",
    status: "empty",
    read_only: true,
    execution_notice: "Read-only resumption summary.",
    preview: null,
    last_verified_objective: null,
    subjects: [],
    user_decisions: [],
    verified_outcomes: [],
    assistant_recommendations: [],
    outstanding_work: [],
    blockers: [],
    unsent_draft: { present: false, char_count: 0, attachment_count: 0 },
    source_message_ids: [],
    summary_revision: { message_count: 0, last_message_id: null, transcript_digest: "0", is_current: false, stored_at: null },
  });
  state.search.mockReset().mockResolvedValue({ hits: [], has_more: false });
  state.patch.mockReset().mockResolvedValue({});
  state.put.mockReset().mockResolvedValue({ success: true });
  state.del.mockReset().mockResolvedValue({ success: true });
  state.archiveSession.mockReset().mockResolvedValue(true);
  state.scopeCurrent = true;
  state.updateSessionTitle.mockReset().mockResolvedValue(true);
  state.deleteSession.mockReset().mockResolvedValue(true);
  state.deleteSessionWithOutcome.mockReset().mockResolvedValue({ deleted: true, replacementCreated: true, historyRefreshed: true });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("CopilotKit consumer session adapter", () => {
  it("does not mount an SDK chat while canonical sessions load", () => {
    state.isLoadingSessions = true;
    render(<KarenCopilotConsumerChat />);
    expect(screen.getByRole("status").textContent).toContain("Loading conversations");
    expect(screen.queryByTestId("owned-copilot-chat")).toBeNull();
    expect(state.mounts).toHaveLength(0);
  });

  it("requires a durable new session instead of inventing a local thread", async () => {
    render(<KarenCopilotConsumerChat />);
    expect(screen.queryByTestId("owned-copilot-chat")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "New conversation" }));
    await waitFor(() => expect(state.createNewSession).toHaveBeenCalledTimes(1));
    expect(state.mounts).toHaveLength(0);
  });

  it("offers saved-conversation recovery when no active conversation is verified", async () => {
    state.currentSession = null;
    state.sessions = [
      { id: FIRST, title: "Saved conversation" },
      { id: SECOND, title: "Other conversation" },
    ];
    state.loadSession.mockResolvedValue(true);
    state.search.mockResolvedValue({ hits: [searchHit(FIRST, "Saved conversation")], has_more: false });
    render(<KarenCopilotConsumerChat />);
    expect(screen.getByRole("group", { name: "Saved conversations" })).not.toBeNull();
    fireEvent.change(screen.getByRole("searchbox", { name: "Recover an existing conversation" }), {
      target: { value: "saved" },
    });
    expect(screen.queryByRole("button", { name: "Other conversation" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^Search$/ }));
    fireEvent.click(await screen.findByRole("button", { name: /Saved conversation Title match/ }));
    await waitFor(() => expect(state.loadSession).toHaveBeenCalledWith(FIRST, { canonicalOnly: true }));
    expect(state.createNewSession).not.toHaveBeenCalled();
    expect(state.mounts).toHaveLength(0);
  });

  it("does not claim recovery when saved-conversation verification fails", async () => {
    state.currentSession = null;
    state.sessions = [{ id: FIRST, title: "Unavailable conversation" }];
    state.loadSession.mockResolvedValue(false);
    render(<KarenCopilotConsumerChat />);
    fireEvent.click(screen.getByRole("button", { name: "Unavailable conversation" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("not verified"));
    expect(screen.getByRole("group", { name: "Saved conversations" })).not.toBeNull();
    expect(state.createNewSession).not.toHaveBeenCalled();
  });

  it("never creates a replacement when the pinned conversation cannot be verified", () => {
    state.strictInitialSession = true;
    state.error = "The requested conversation could not be verified.";
    render(<KarenCopilotConsumerChat />);
    expect(screen.getByRole("alert").textContent).toContain("could not be verified");
    expect(screen.queryByRole("button", { name: "New conversation" })).toBeNull();
    expect(state.createNewSession).not.toHaveBeenCalled();
    expect(state.mounts).toHaveLength(0);
  });

  it("fails closed on an unavailable strict acceptance conversation without offering a replacement", () => {
    state.strictInitialSession = true;
    state.error = "The requested conversation could not be verified. No replacement conversation was created.";
    render(<KarenCopilotConsumerChat />);
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("No replacement conversation was created.");
    expect(screen.queryByRole("button", { name: "New conversation" })).toBeNull();
    expect(screen.queryByTestId("owned-copilot-chat")).toBeNull();
    expect(state.createNewSession).not.toHaveBeenCalled();
    expect(state.loadSession).not.toHaveBeenCalled();
    expect(state.mounts).toHaveLength(0);
  });

  it("locks navigation to an already verified strictly pinned conversation", () => {
    state.strictInitialSession = true;
    state.currentSession = { id: FIRST, title: "Pinned conversation" };
    state.sessions = [
      { id: FIRST, title: "Pinned conversation" },
      { id: SECOND, title: "Another owned conversation" },
    ];
    render(<KarenCopilotConsumerChat />);
    expect(screen.getByTestId("owned-copilot-chat").textContent).toBe(FIRST);
    expect(screen.queryByRole("button", { name: "Find conversations" })).toBeNull();
    expect(screen.queryByRole("button", { name: "New conversation" })).toBeNull();
    expect(screen.queryByRole("searchbox", { name: "Find a conversation" })).toBeNull();
    expect(state.createNewSession).not.toHaveBeenCalled();
    expect(state.loadSession).not.toHaveBeenCalled();
  });

  it("offers an explicit recovery handoff through the existing SessionProvider only in consumer chat", async () => {
    state.currentSession = { id: FIRST, title: "Saved conversation" };
    state.sessions = [{ id: FIRST, title: "Saved conversation" }];
    render(<KarenCopilotConsumerChat />);
    expect(typeof state.onStartNewConversation).toBe("function");
    expect(state.createNewSession).not.toHaveBeenCalled();
    await act(async () => {
      await state.onStartNewConversation?.();
    });
    expect(state.createNewSession).toHaveBeenCalledTimes(1);
    // Navigation does not forge a new SDK thread or replace currentSession.
    expect(screen.getByTestId("owned-copilot-chat").textContent).toBe(FIRST);
  });

  it("does not offer transcript handoff in the strict acceptance chat", () => {
    state.strictInitialSession = true;
    state.currentSession = { id: FIRST, title: "Pinned conversation" };
    state.sessions = [{ id: FIRST, title: "Pinned conversation" }];
    render(<KarenCopilotConsumerChat />);
    expect(state.onStartNewConversation).toBeUndefined();
    expect(state.createNewSession).not.toHaveBeenCalled();
  });

  it("binds the authorized selected session and opens a server search hit", async () => {
    state.currentSession = { id: FIRST, title: "Project Alpha" };
    state.sessions = [
      { id: FIRST, title: "Project Alpha" },
      { id: SECOND, title: "Research Beta" },
    ];
    render(<KarenCopilotConsumerChat />);
    expect(screen.getByTestId("owned-copilot-chat").textContent).toBe(FIRST);
    fireEvent.click(screen.getByRole("button", { name: "Find conversations" }));
    const search = screen.getByRole("searchbox", { name: "Find a conversation" });
    state.search.mockResolvedValue({ hits: [searchHit(SECOND, "Research Beta")], has_more: false });
    fireEvent.change(search, { target: { value: "beta" } });
    expect(screen.queryByRole("button", { name: "Project Alpha" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^Search$/ }));
    fireEvent.click(await screen.findByRole("button", { name: /Research Beta Title match/ }));
    await waitFor(() => expect(state.loadSession).toHaveBeenCalledWith(SECOND, { canonicalOnly: true }));
    expect(screen.queryByRole("searchbox")).toBeNull();
    // No optimistic local session switch: SessionProvider decides the identity.
    expect(screen.getByTestId("owned-copilot-chat").textContent).toBe(FIRST);
  });

  it("finds an older message outside the loaded page with authenticated transport", async () => {
    state.currentSession = { id: FIRST, title: "Current conversation" };
    state.sessions = [state.currentSession];
    const older = { ...searchHit(SECOND, "Older thread", "Wa a gwaan?"),
      match_kind: "message", message_id: FIRST };
    state.search.mockResolvedValue({ hits: [older], has_more: false });
    render(<KarenCopilotConsumerChat />);
    fireEvent.click(screen.getByRole("button", { name: "Find conversations" }));
    fireEvent.change(screen.getByRole("searchbox", { name: "Find a conversation" }), { target: { value: "Wa a gwaan?" } });
    expect(state.search).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /^Search$/ }));
    expect(await screen.findByText("Wa a gwaan?")).not.toBeNull();
    expect(state.search).toHaveBeenCalledWith("/api/conversations/search",
      { text: "Wa a gwaan?", limit: 20 }, { signal: expect.any(AbortSignal) },
      { tenant_id: "tenant-a", user_id: "user-a", revision: 1 });
    const resultButton = screen.getByRole("button", { name: "Older thread Message match" });
    const descriptionId = resultButton.getAttribute("aria-describedby");
    expect(descriptionId).toBeTruthy();
    expect(document.getElementById(descriptionId!)?.textContent).toBe("Wa a gwaan?");
    fireEvent.click(resultButton);
    await waitFor(() => expect(state.loadSession).toHaveBeenCalledWith(SECOND, { canonicalOnly: true }));
    expect(state.createNewSession).not.toHaveBeenCalled();
  });

  it("distinguishes an authorized empty result from a failed request even with no loaded history", async () => {
    render(<KarenCopilotConsumerChat />);
    const search = screen.getByRole("searchbox", { name: "Recover an existing conversation" });
    fireEvent.change(search, { target: { value: "older conversation" } });
    fireEvent.click(screen.getByRole("button", { name: /^Search$/ }));
    expect(await screen.findByText("No matching eligible conversations.")).not.toBeNull();
    state.search.mockRejectedValue(new Error("private backend detail"));
    fireEvent.click(screen.getByRole("button", { name: /^Search$/ }));
    expect(await screen.findByText("Conversation search is unavailable. Retry using Search.")).not.toBeNull();
    expect(screen.queryByText("No matching eligible conversations.")).toBeNull();
    expect(screen.queryByText("private backend detail")).toBeNull();
    expect(state.loadSession).not.toHaveBeenCalled();
  });

  it("discards late results after query changes", async () => {
    let finish!: (value: unknown) => void;
    state.search.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    state.currentSession = { id: FIRST, title: "Current conversation" };
    render(<KarenCopilotConsumerChat />);
    fireEvent.click(screen.getByRole("button", { name: "Find conversations" }));
    const search = screen.getByRole("searchbox", { name: "Find a conversation" });
    fireEvent.change(search, { target: { value: "old" } });
    fireEvent.click(screen.getByRole("button", { name: /^Search$/ }));
    fireEvent.change(search, { target: { value: "new" } });
    expect(state.search.mock.calls[0][2].signal.aborted).toBe(true);
    await act(async () => finish({ hits: [searchHit(SECOND, "Stale result")], has_more: false }));
    expect(screen.queryByText("Stale result")).toBeNull();
    expect(state.loadSession).not.toHaveBeenCalled();
  });

  it("passes the exact server cursor to the next search page", async () => {
    const hits = Array.from({ length: 20 }, (_, i) =>
      searchHit(`00000000-0000-4000-8000-${(20-i).toString().padStart(12, "0")}`, `Result ${i}`));
    state.search.mockResolvedValueOnce({ hits, has_more: true })
      .mockResolvedValueOnce({ hits: [{ ...searchHit(SECOND, "Final page"),
        updated_at: "2026-11-28T12:00:00.123455" }], has_more: false });
    render(<KarenCopilotConsumerChat />);
    fireEvent.change(screen.getByRole("searchbox", { name: "Recover an existing conversation" }), { target: { value: "needle" } });
    fireEvent.click(screen.getByRole("button", { name: /^Search$/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Next page" }));
    const finalResult = await screen.findByRole("button", { name: "Final page Title match" });
    expect(finalResult.getAttribute("data-conversation-id")).toBe(SECOND);
    expect(screen.getAllByText("Final page")).toHaveLength(1);
    expect(finalResult.hasAttribute("aria-describedby")).toBe(false);
    expect(state.search.mock.calls[1][1]).toEqual({
      text: "needle", limit: 20, before_updated_at: hits[19].updated_at,
      before_conversation_id: hits[19].conversation_id,
    });
    expect(screen.queryByText("Result 0")).toBeNull();
    expect(screen.queryByRole("button", { name: "Next page" })).toBeNull();
  });

  it("rejects a page that repeats or moves ahead of the exact microsecond cursor", async () => {
    const hits = Array.from({ length: 20 }, (_, i) =>
      searchHit(`00000000-0000-4000-8000-${(20-i).toString().padStart(12, "0")}`, `Result ${i}`));
    state.search.mockResolvedValueOnce({ hits, has_more: true })
      .mockResolvedValueOnce({ hits: [searchHit(SECOND, "Wrong page")], has_more: false });
    render(<KarenCopilotConsumerChat />);
    fireEvent.change(screen.getByRole("searchbox", { name: "Recover an existing conversation" }), { target: { value: "needle" } });
    fireEvent.click(screen.getByRole("button", { name: /^Search$/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Next page" }));
    expect(await screen.findByText("Conversation search is unavailable. Retry using Search.")).not.toBeNull();
    expect(screen.queryByText("Wrong page")).toBeNull();
    expect(state.loadSession).not.toHaveBeenCalled();
  });

  it("withholds results after the captured principal is no longer current", async () => {
    let finish!: (value: unknown) => void;
    state.search.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    render(<KarenCopilotConsumerChat />);
    fireEvent.change(screen.getByRole("searchbox", { name: "Recover an existing conversation" }), { target: { value: "private" } });
    fireEvent.click(screen.getByRole("button", { name: /^Search$/ }));
    state.scopeCurrent = false;
    await act(async () => finish({ hits: [searchHit(SECOND, "Private result")], has_more: false }));
    expect(screen.queryByText("Private result")).toBeNull();
    expect(state.loadSession).not.toHaveBeenCalled();
  });

  it("keeps history open and reports an unverified session load", async () => {
    state.currentSession = { id: FIRST, title: "Current conversation" };
    state.sessions = [
      { id: FIRST, title: "Current conversation" },
      { id: SECOND, title: "Unavailable conversation" },
    ];
    state.loadSession.mockResolvedValue(false);
    render(<KarenCopilotConsumerChat />);
    fireEvent.click(screen.getByRole("button", { name: "Find conversations" }));
    fireEvent.click(screen.getByRole("button", { name: "Unavailable conversation" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("not verified"));
    expect(screen.getByRole("searchbox", { name: "Find a conversation" })).not.toBeNull();
    expect(screen.getByTestId("owned-copilot-chat").textContent).toBe(FIRST);
  });

  it("renames through the existing session authority only after confirmed persistence", async () => {
    state.currentSession = { id: FIRST, title: "Original title" };
    state.sessions = [{ id: FIRST, title: "Original title" }];
    render(<KarenCopilotConsumerChat />);
    fireEvent.click(screen.getByRole("button", { name: "Conversation options" }));
    fireEvent.click(screen.getByRole("button", { name: "Rename conversation" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Conversation title" }), {
      target: { value: "  New title  " },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save title" }));
    await waitFor(() => expect(state.updateSessionTitle).toHaveBeenCalledWith(FIRST, "New title"));
    expect(state.deleteSessionWithOutcome).not.toHaveBeenCalled();
  });

  it("prevents accidental deletion and delegates only after explicit confirmation", async () => {
    state.currentSession = { id: FIRST, title: "Protected" };
    state.sessions = [{ id: FIRST, title: "Protected" }];
    render(<KarenCopilotConsumerChat />);
    fireEvent.click(screen.getByRole("button", { name: "Conversation options" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete conversation" }));
    expect(state.deleteSessionWithOutcome).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Keep conversation" }));
    expect(state.deleteSessionWithOutcome).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Delete conversation" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm delete" }));
    await waitFor(() => expect(state.deleteSessionWithOutcome).toHaveBeenCalledWith(FIRST));
  });

  it("cancels pending conversation management when the selected conversation changes", () => {
    state.currentSession = { id: FIRST, title: "First conversation" };
    state.sessions = [
      { id: FIRST, title: "First conversation" },
      { id: SECOND, title: "Second conversation" },
    ];
    const view = render(<KarenCopilotConsumerChat />);
    fireEvent.click(screen.getByRole("button", { name: "Conversation options" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete conversation" }));
    expect(screen.getByRole("group", { name: "Confirm conversation deletion" })).not.toBeNull();

    state.currentSession = { id: SECOND, title: "Second conversation" };
    view.rerender(<KarenCopilotConsumerChat />);

    expect(screen.queryByRole("group", { name: "Confirm conversation deletion" })).toBeNull();
    expect(screen.queryByRole("textbox", { name: "Conversation title" })).toBeNull();
    expect(state.deleteSessionWithOutcome).not.toHaveBeenCalled();
    expect(state.updateSessionTitle).not.toHaveBeenCalled();
    expect(screen.getByTestId("owned-copilot-chat").textContent).toBe(SECOND);
  });

  it("keeps delete confirmation open when canonical deletion is rejected", async () => {
    state.currentSession = { id: FIRST, title: "Original" };
    state.sessions = [{ id: FIRST, title: "Original" }];
    state.deleteSessionWithOutcome.mockResolvedValue({ deleted: false, replacementCreated: null, historyRefreshed: null });
    render(<KarenCopilotConsumerChat />);
    fireEvent.click(screen.getByRole("button", { name: "Conversation options" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete conversation" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm delete" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("could not delete"));
    expect(screen.getByRole("group", { name: "Confirm conversation deletion" })).not.toBeNull();
    expect(screen.getByTestId("owned-copilot-chat").textContent).toBe(FIRST);
  });

  it("reports an acknowledged deletion when replacement creation fails", async () => {
    state.currentSession = { id: FIRST, title: "Original" };
    state.sessions = [{ id: FIRST, title: "Original" }];
    state.deleteSessionWithOutcome.mockResolvedValue({
      deleted: true, replacementCreated: false, historyRefreshed: true,
    });
    render(<KarenCopilotConsumerChat />);
    fireEvent.click(screen.getByRole("button", { name: "Conversation options" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete conversation" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm delete" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("could not be created"));
    expect(screen.queryByRole("group", { name: "Confirm conversation deletion" })).toBeNull();
  });

  it("reports history refresh failure without claiming deletion failed", async () => {
    state.currentSession = { id: FIRST, title: "Original" };
    state.sessions = [{ id: FIRST, title: "Original" }];
    state.deleteSessionWithOutcome.mockResolvedValue({
      deleted: true, replacementCreated: true, historyRefreshed: false,
    });
    render(<KarenCopilotConsumerChat />);
    fireEvent.click(screen.getByRole("button", { name: "Conversation options" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete conversation" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm delete" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("history list could not be refreshed"));
    expect(screen.queryByRole("group", { name: "Confirm conversation deletion" })).toBeNull();
  });

  it("disables conversation management while a verified run is active", () => {
    state.currentSession = { id: FIRST, title: "Running" };
    state.sessions = [{ id: FIRST, title: "Running" }];
    render(<KarenCopilotConsumerChat />);
    const busy = state.onBusyChange;
    if (!busy) throw new Error("Missing run callback");
    act(() => busy(true));
    expect(screen.getByRole("button", { name: "Conversation options" }).hasAttribute("disabled")).toBe(true);
    expect(state.updateSessionTitle).not.toHaveBeenCalled();
    expect(state.deleteSessionWithOutcome).not.toHaveBeenCalled();
  });

  it("uses the existing backend catalog to request a model without choosing runtime execution", () => {
    state.currentSession = { id: FIRST, title: "Project Alpha" };
    state.sessions = [{ id: FIRST, title: "Project Alpha" }];
    render(<KarenCopilotConsumerChat />);
    expect(state.modelProps.at(-1)).toEqual({ preferredProvider: null, preferredModel: null, workspaceRunId: null });
    expect(screen.getByRole("region", { name: "Conversation model preferences" })).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Choose available model" }));
    expect(state.modelProps.at(-1)).toEqual({
      preferredProvider: "local", preferredModel: "selected-model", workspaceRunId: null,
    });
  });

  it("opens real provider configuration without changing the requested executor", () => {
    state.currentSession = { id: FIRST, title: "Project Alpha" };
    state.sessions = [{ id: FIRST, title: "Project Alpha" }];
    const openProviders = vi.fn();
    render(<KarenCopilotConsumerChat onOpenProviderSettings={openProviders} />);
    fireEvent.click(screen.getByRole("button", { name: "Configure providers" }));
    expect(openProviders).toHaveBeenCalledTimes(1);
    expect(state.modelProps.at(-1)).toEqual({
      preferredProvider: null, preferredModel: null, workspaceRunId: null,
    });
  });

  it("freezes model preferences during an in-flight turn", () => {
    state.currentSession = { id: FIRST, title: "Project Alpha" };
    state.sessions = [{ id: FIRST, title: "Project Alpha" }];
    render(<KarenCopilotConsumerChat />);
    fireEvent.click(screen.getByRole("button", { name: "Choose available model" }));
    const busy = state.onBusyChange;
    const change = state.onModelChange;
    if (!busy || !change) throw new Error("Missing canonical callbacks");
    act(() => busy(true));
    expect(screen.getByText(/Model changes are unavailable while Karen is processing this message/).textContent).toContain("Model changes are unavailable");
    act(() => change(null));
    expect(state.modelProps.at(-1)).toEqual({
      preferredProvider: "local", preferredModel: "selected-model", workspaceRunId: null,
    });
    act(() => busy(false));
    act(() => change(null));
    expect(state.modelProps.at(-1)).toEqual({
      preferredProvider: null, preferredModel: null, workspaceRunId: null,
    });
  });

  it("preserves the canonical Agent Runtime handoff in its owned conversation", () => {
    state.currentSession = { id: FIRST, title: "Agent Runtime" };
    state.sessions = [{ id: FIRST, title: "Agent Runtime" }];
    state.workspaceRunId = "run_approved_17";
    render(<KarenCopilotConsumerChat />);
    expect(state.modelProps.at(-1)?.workspaceRunId).toBe("run_approved_17");
  });

  it("blocks conversation changes while an owned CopilotKit run is active", () => {
    state.currentSession = { id: FIRST, title: "Original" };
    state.sessions = [
      { id: FIRST, title: "Original" },
      { id: SECOND, title: "Other" },
    ];
    render(<KarenCopilotConsumerChat />);
    const busy = state.onBusyChange;
    if (!busy) throw new Error("Missing run-state callback");
    act(() => busy(true));
    const history = screen.getByRole("button", { name: "Find conversations" });
    const create = screen.getByRole("button", { name: "New conversation" });
    expect(history.hasAttribute("disabled")).toBe(true);
    expect(create.hasAttribute("disabled")).toBe(true);
    fireEvent.click(history);
    fireEvent.click(create);
    expect(state.createNewSession).not.toHaveBeenCalled();
    expect(state.loadSession).not.toHaveBeenCalled();
    expect(screen.getByTestId("owned-copilot-chat").textContent).toBe(FIRST);
    act(() => busy(false));
    expect(history.hasAttribute("disabled")).toBe(false);
    expect(create.hasAttribute("disabled")).toBe(false);
  });

  it("reports a failed session switch without mounting an unverified thread", async () => {
    state.currentSession = { id: FIRST, title: "Original" };
    state.sessions = [
      { id: FIRST, title: "Original" },
      { id: SECOND, title: "Restricted" },
    ];
    state.loadSession.mockRejectedValue(new Error("unauthorized"));
    render(<KarenCopilotConsumerChat />);
    fireEvent.click(screen.getByRole("button", { name: "Find conversations" }));
    fireEvent.click(screen.getByRole("button", { name: "Restricted" }));
    await waitFor(() =>
      expect(screen.getByRole("alert").textContent).toContain("could not be saved")
    );
    expect(screen.getByTestId("owned-copilot-chat").textContent).toBe(FIRST);
  });

  it("does not issue duplicate creates while the canonical store is pending", async () => {
    let resolve!: () => void;
    state.createNewSession.mockImplementation(() => new Promise<void>(r => { resolve = r; }));
    render(<KarenCopilotConsumerChat />);
    const button = screen.getByRole("button", { name: "New conversation" });
    fireEvent.click(button);
    expect(button.hasAttribute("disabled")).toBe(true);
    fireEvent.click(button);
    expect(state.createNewSession).toHaveBeenCalledTimes(1);
    resolve();
    await waitFor(() => expect(button.hasAttribute("disabled")).toBe(false));
  });

  it("groups conversations by date, discloses partial list count, supports load-more/retry, and refreshes after completed turns", async () => {
    const now = new Date();
    const olderDate = new Date(now.getTime() - 14 * 24 * 60 * 60 * 1000);
    state.currentSession = { id: FIRST, title: "Today work" };
    state.sessions = [
      { id: FIRST, title: "Today work", updatedAt: now, messageCount: 4 },
      { id: SECOND, title: "Older archive", updatedAt: olderDate, messageCount: 1 },
    ];
    state.totalSessionCount = 5;
    state.hasMoreSessions = true;
    const view = render(<KarenCopilotConsumerChat />);

    // Transitioning busy false -> no refresh; busy true -> false triggers post-turn refresh
    expect(state.refreshSessions).not.toHaveBeenCalled();
    act(() => state.onBusyChange?.(true));
    act(() => state.onBusyChange?.(false));
    expect(state.refreshSessions).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "Find conversations" }));
    expect(screen.getByText("Showing 2 of 5 conversations")).not.toBeNull();
    expect(screen.getByRole("group", { name: "Today" })).not.toBeNull();
    expect(screen.getByRole("group", { name: "Older" })).not.toBeNull();
    expect(screen.getByRole("button", { name: "Today work" })).not.toBeNull();
    expect(screen.getByRole("button", { name: "Older archive" })).not.toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Load more conversations" }));
    await waitFor(() => expect(state.loadMoreSessions).toHaveBeenCalledTimes(1));

    state.sessionsListError = "Unable to load more conversations. Try again.";
    state.isLoadingMoreSessions = true;
    view.rerender(<KarenCopilotConsumerChat />);
    expect(screen.getByRole("button", { name: "Loading more conversations…" }).hasAttribute("disabled")).toBe(true);
    expect(screen.getByRole("alert").textContent).toContain("Unable to load more conversations");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(state.refreshSessions).toHaveBeenCalledTimes(2));
  });

  it("renders conversation summary previews and read-only Resume brief with refresh and principal safety", async () => {
    state.currentSession = { id: FIRST, title: "Morning News Briefing" };
    state.sessions = [
      { id: FIRST, title: "Morning News Briefing", updatedAt: new Date(), messageCount: 4, summary: "1 verified result · awaiting input" } as never,
    ];
    state.get.mockResolvedValueOnce({
      schema_version: "recall_summary_v1",
      conversation_id: FIRST,
      title: "Morning News Briefing",
      status: "ready",
      read_only: true,
      execution_notice: "Read-only resumption summary. Opening or refreshing this view does not repeat any previous tool call, schedule, or agent run.",
      preview: "Morning News Briefing · 1 verified result",
      last_verified_objective: { text: "What are your capabilities?", actor: "user", source_message_id: "m1" },
      subjects: ["Capabilities"],
      user_decisions: [{ text: "Yes, prepare a morning briefing", actor: "user", source_message_id: "m3" }],
      verified_outcomes: [{ kind: "runtime_observation", summary: "Observed 11 core contracts", verified: true, source_message_id: "m2" }],
      assistant_recommendations: [{ text: "prepare a morning briefing of relevant news", actor: "assistant", executed: false, source_message_id: "m2" }],
      outstanding_work: [{ kind: "pending_clarification", summary: "Awaiting user input (automation.details): missing: local_time", slot: "automation.details", missing_fields: ["local_time"], source_message_id: "m4" }],
      blockers: [{ kind: "capability_blocker", reason: "automation_requirements_missing", summary: "Specify time and timezone", source_message_id: "m4" }],
      unsent_draft: { present: false, char_count: 0, attachment_count: 0 },
      source_message_ids: ["m1", "m2", "m3", "m4"],
      summary_revision: { message_count: 4, last_message_id: "m4", transcript_digest: "abc", is_current: false, stored_at: null },
    });

    const view = render(<KarenCopilotConsumerChat />);
    // Never fetches /recall eagerly on mount
    expect(state.get).not.toHaveBeenCalled();

    // Preview shown in history drawer without altering accessible button name
    fireEvent.click(screen.getByRole("button", { name: "Find conversations" }));
    expect(screen.getByRole("button", { name: "Morning News Briefing" })).not.toBeNull();
    expect(screen.getByText("1 verified result · awaiting input")).not.toBeNull();

    // Opening Resume brief fetches /recall once and displays verified vs suggested vs outstanding work
    fireEvent.click(screen.getByRole("button", { name: "Resume brief" }));
    const panel = await screen.findByRole("region", { name: "Conversation resumption brief" });
    expect(state.get).toHaveBeenCalledWith(
      `/api/conversations/${FIRST}/recall`,
      { tenant_id: "tenant-a", user_id: "user-a", revision: 1 },
    );
    expect(panel.textContent).toContain("Observed 11 core contracts");
    expect(panel.textContent).toContain("Suggested next steps (not executed)");
    expect(panel.textContent).toContain("prepare a morning briefing of relevant news");
    expect(panel.textContent).toContain("Awaiting user input (automation.details)");

    // Refresh summary calls /recall/refresh and refreshes history list
    state.search.mockResolvedValueOnce({
      schema_version: "recall_summary_v1",
      conversation_id: FIRST,
      title: "Morning News Briefing",
      status: "ready",
      read_only: true,
      execution_notice: "Read-only resumption summary.",
      preview: "Morning News Briefing · refreshed",
      last_verified_objective: { text: "What are your capabilities?", actor: "user", source_message_id: "m1" },
      subjects: ["Capabilities"],
      user_decisions: [],
      verified_outcomes: [],
      assistant_recommendations: [],
      outstanding_work: [],
      blockers: [],
      unsent_draft: { present: false, char_count: 0, attachment_count: 0 },
      source_message_ids: ["m1"],
      summary_revision: { message_count: 4, last_message_id: "m4", transcript_digest: "abc", is_current: true, stored_at: "2026-12-01T19:00:00Z" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Refresh summary" }));
    await waitFor(() =>
      expect(state.search).toHaveBeenCalledWith(
        `/api/conversations/${FIRST}/recall/refresh`,
        {},
        {},
        { tenant_id: "tenant-a", user_id: "user-a", revision: 1 },
      ),
    );
    expect(state.refreshSessions).toHaveBeenCalled();

    // Switching conversations closes and resets the Resume brief panel
    state.currentSession = { id: SECOND, title: "Other Thread" };
    view.rerender(<KarenCopilotConsumerChat />);
    expect(screen.queryByRole("region", { name: "Conversation resumption brief" })).toBeNull();
  });

  it("supports Smart hybrid search with date/archived filters, honest semantic disclosure, and relevance pagination", async () => {
    const ARCHIVED_ID = "00000000-0000-4000-8000-000000000099";
    state.currentSession = { id: FIRST, title: "Active Thread" };
    state.sessions = [state.currentSession];
    const page1Hits = Array.from({ length: 20 }, (_, idx) => ({
      conversation_id: `00000000-0000-4000-8000-${(50 - idx).toString().padStart(12, "0")}`,
      title: `Match ${idx}`,
      updated_at: "2026-11-30T12:00:00.000000",
      is_active: true,
      match_kind: "fts",
      match_signals: ["full_text"],
      relevance_score: 2.5 - idx * 0.05,
      excerpt: `Stopwatch time plugin excerpt ${idx}`,
      message_id: SECOND,
    }));
    state.search
      .mockResolvedValueOnce({
        hits: page1Hits,
        has_more: true,
        retrieval_mode: "hybrid_lexical_fts_semantic",
        semantic_status: "applied",
      })
      .mockResolvedValueOnce({
        hits: [
          {
            conversation_id: ARCHIVED_ID,
            title: "Archived Timer Idea",
            updated_at: "2026-11-15T10:00:00.000000",
            is_active: false,
            match_kind: "semantic",
            match_signals: ["semantic"],
            relevance_score: 0.72,
            excerpt: "Older stopwatch planning notes",
            message_id: null,
          },
        ],
        has_more: false,
        retrieval_mode: "hybrid_lexical_fts_semantic",
        semantic_status: "applied",
      });

    render(<KarenCopilotConsumerChat />);
    fireEvent.click(screen.getByRole("button", { name: "Find conversations" }));
    fireEvent.click(screen.getByRole("button", { name: "Smart hybrid" }));

    fireEvent.change(screen.getByRole("combobox", { name: "Date filter" }), { target: { value: "30d" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "Include archived" }));
    fireEvent.change(screen.getByRole("searchbox", { name: "Find a conversation" }), {
      target: { value: "time management integration" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^Search$/ }));

    expect(await screen.findByText("Hybrid search: exact + full-text + semantic")).not.toBeNull();
    expect(state.search).toHaveBeenCalledWith(
      "/api/conversations/search/hybrid",
      expect.objectContaining({
        text: "time management integration",
        limit: 20,
        include_archived: true,
        include_semantic: true,
        sort: "relevance",
        updated_after: expect.any(String),
      }),
      { signal: expect.any(AbortSignal) },
      { tenant_id: "tenant-a", user_id: "user-a", revision: 1 },
    );

    fireEvent.click(await screen.findByRole("button", { name: "Next page" }));
    const archivedBtn = await screen.findByRole("button", { name: /Archived Timer Idea Semantic/ });
    expect(archivedBtn.textContent).toContain("Archived");
    expect(state.search).toHaveBeenNthCalledWith(
      2,
      "/api/conversations/search/hybrid",
      expect.objectContaining({
        before_score: page1Hits[19].relevance_score,
        before_updated_at: page1Hits[19].updated_at,
        before_conversation_id: page1Hits[19].conversation_id,
      }),
      { signal: expect.any(AbortSignal) },
      { tenant_id: "tenant-a", user_id: "user-a", revision: 1 },
    );

    fireEvent.click(archivedBtn);
    await waitFor(() => expect(state.loadSession).toHaveBeenCalledWith(ARCHIVED_ID, { canonicalOnly: true }));
  });

  it("lazy-loads collections and non-authoritative suggested groups, saves suggestions, and deletes safely", async () => {
    const COL_ID = "33333333-3333-4333-8333-333333333333";
    state.currentSession = { id: FIRST, title: "Stopwatch Chat Integration" };
    state.sessions = [state.currentSession, { id: SECOND, title: "Stopwatch Plugin Mobile" }];

    state.get.mockImplementation(async (endpoint: string) => {
      if (endpoint === "/api/conversations/collections") {
        return {
          collections: [
            {
              collection_id: COL_ID,
              name: "Stopwatch Work",
              description: null,
              conversation_ids: [FIRST],
              conversation_count: 1,
              created_at: "2026-12-01T12:00:00Z",
              updated_at: "2026-12-01T12:00:00Z",
            },
          ],
        };
      }
      if (endpoint.startsWith(`/api/conversations?collection_id=${COL_ID}`)) {
        return {
          conversations: [{ id: FIRST, title: "Stopwatch Chat Integration", is_active: true }],
          total_count: 1,
          has_more: false,
        };
      }
      if (endpoint === "/api/conversations/organization/suggestions") {
        return {
          groups: [
            {
              suggestion_key: "topic:stopwatch-time-plugin",
              suggested_name: "Stopwatch & Time Plugin",
              group_kind: "topic",
              authority: "suggested",
              persisted: false,
              reasons: ["Shared stopwatch / time plugin terms (2 conversations)"],
              shared_terms: ["stopwatch", "plugin"],
              members: [
                { conversation_id: FIRST, title: "Stopwatch Chat Integration", updated_at: "2026-12-01T12:00:00Z", is_active: true },
                { conversation_id: SECOND, title: "Stopwatch Plugin Mobile", updated_at: "2026-12-01T11:00:00Z", is_active: true },
              ],
            },
          ],
        };
      }
      return {};
    });

    state.search.mockResolvedValueOnce({
      collection_id: COL_ID,
      name: "Stopwatch & Time Plugin",
      description: null,
      conversation_ids: [FIRST, SECOND],
      conversation_count: 2,
      created_at: "2026-12-01T12:05:00Z",
      updated_at: "2026-12-01T12:05:00Z",
    });
    state.patch.mockResolvedValueOnce({
      collection_id: COL_ID,
      name: "Renamed Stopwatch",
      description: null,
      conversation_ids: [FIRST],
      conversation_count: 1,
      created_at: "2026-12-01T12:00:00Z",
      updated_at: "2026-12-01T12:06:00Z",
    });

    render(<KarenCopilotConsumerChat />);
    // Zero collection or suggestion calls on boot!
    expect(state.get).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Find conversations" }));
    fireEvent.click(screen.getByRole("tab", { name: "Suggested groups" }));

    expect(await screen.findByText(/Suggested groups \(not saved\)/)).not.toBeNull();
    expect(await screen.findByText("Stopwatch & Time Plugin")).not.toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Save as collection" }));
    await waitFor(() =>
      expect(state.search).toHaveBeenCalledWith(
        "/api/conversations/collections",
        { name: "Stopwatch & Time Plugin", conversation_ids: [FIRST, SECOND] },
        {},
        { tenant_id: "tenant-a", user_id: "user-a", revision: 1 },
      ),
    );

    fireEvent.click(screen.getByRole("tab", { name: "Collections" }));
    const colExpand = await screen.findByRole("button", { name: /Stopwatch Work/ });
    fireEvent.click(colExpand);
    expect(await screen.findByRole("button", { name: "Stopwatch Chat Integration" })).not.toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Rename" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Collection name" }), { target: { value: "Renamed Stopwatch" } });
    fireEvent.click(screen.getByRole("button", { name: "Save name" }));
    await waitFor(() =>
      expect(state.patch).toHaveBeenCalledWith(
        `/api/conversations/collections/${COL_ID}`,
        { name: "Renamed Stopwatch" },
        {},
        { tenant_id: "tenant-a", user_id: "user-a", revision: 1 },
      ),
    );

    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(screen.getByText(/Conversations remain in your history/)).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Confirm delete collection" }));
    await waitFor(() =>
      expect(state.del).toHaveBeenCalledWith(
        `/api/conversations/collections/${COL_ID}`,
        undefined,
        {},
        { tenant_id: "tenant-a", user_id: "user-a", revision: 1 },
      ),
    );
  });

  it("supports archiving/restoring, collection membership toggle, and recall related navigation", async () => {
    const COL_ID = "44444444-4444-4444-8444-444444444444";
    state.currentSession = { id: FIRST, title: "Active Thread", isArchived: false };
    state.sessions = [state.currentSession];
    state.get.mockImplementation(async (endpoint: string) => {
      if (endpoint === "/api/conversations/collections") {
        return {
          collections: [
            {
              collection_id: COL_ID,
              name: "Planning",
              description: null,
              conversation_ids: [],
              conversation_count: 0,
              created_at: "2026-12-01T12:00:00Z",
              updated_at: "2026-12-01T12:00:00Z",
            },
          ],
        };
      }
      if (endpoint === `/api/conversations/${FIRST}/recall`) {
        return {
          schema_version: "recall_summary_v1",
          conversation_id: FIRST,
          title: "Active Thread",
          status: "ready",
          read_only: true,
          execution_notice: "Read-only resumption summary.",
          preview: "Plan afternoon briefing",
          last_verified_objective: { text: "Plan afternoon", actor: "user", source_message_id: "m1" },
          subjects: ["Planning"],
          user_decisions: [],
          verified_outcomes: [],
          assistant_recommendations: [],
          outstanding_work: [],
          blockers: [],
          unsent_draft: { present: false, char_count: 0, attachment_count: 0 },
          source_message_ids: ["m1"],
          summary_revision: { message_count: 1, last_message_id: "m1", transcript_digest: "d1", is_current: true, stored_at: null },
          related_conversations: [
            {
              conversation_id: SECOND,
              title: "Morning Briefing Thread",
              updated_at: "2026-12-01T11:00:00Z",
              is_active: true,
              authority: "suggested",
              persisted: false,
              relationship_kind: "shared_topic",
              score: 0.65,
              reasons: ["Shared focus: Personal Planning & Schedules"],
              shared_terms: ["plan"],
              collection_names: [],
            },
          ],
        };
      }
      return {};
    });

    const view = render(<KarenCopilotConsumerChat />);
    fireEvent.click(screen.getByRole("button", { name: "Conversation options" }));
    fireEvent.click(screen.getByRole("button", { name: "Collections" }));
    fireEvent.click(await screen.findByRole("button", { name: 'Add to "Planning"' }));
    await waitFor(() =>
      expect(state.put).toHaveBeenCalledWith(
        `/api/conversations/collections/${COL_ID}/members/${FIRST}`,
        undefined,
        {},
        { tenant_id: "tenant-a", user_id: "user-a", revision: 1 },
      ),
    );

    fireEvent.click(screen.getByRole("button", { name: "Archive conversation" }));
    await waitFor(() => expect(state.archiveSession).toHaveBeenCalledWith(FIRST, true));

    // When archived, option becomes Restore conversation
    state.currentSession = { id: FIRST, title: "Active Thread", isArchived: true };
    view.rerender(<KarenCopilotConsumerChat />);
    fireEvent.click(screen.getByRole("button", { name: "Conversation options" }));
    expect(screen.getByRole("button", { name: "Restore conversation" })).not.toBeNull();

    // Recall panel renders Related conversations and navigates canonically
    fireEvent.click(screen.getByRole("button", { name: "Resume brief" }));
    const relatedBtn = await screen.findByRole("button", { name: "Morning Briefing Thread" });
    expect(screen.getByText(/Suggested \(not saved\) · Shared focus: Personal Planning & Schedules/)).not.toBeNull();
    fireEvent.click(relatedBtn);
    await waitFor(() => expect(state.loadSession).toHaveBeenCalledWith(SECOND, { canonicalOnly: true }));
  });
});
