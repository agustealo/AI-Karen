import React from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ComponentProps } from "react";

const currentAccount = vi.hoisted(() => ({ fullName: "Zeus" as string | null }));
const attachmentRead = vi.hoisted(() => vi.fn());
const nativeProps = vi.hoisted(() => ({ assistant: vi.fn(), user: vi.fn() }));
vi.mock("@/lib/api", () => ({
  apiClient: { readHistoricalAttachmentText: attachmentRead },
  captureApiPrincipalScope: (tenant_id: string, user_id: string) => ({ tenant_id, user_id, revision: 1 }),
  isCurrentApiPrincipalScope: () => true,
}));

vi.mock("@/lib/useAuth", () => ({
  useAuth: () => ({
    isAuthenticated: currentAccount.fullName !== null,
    isLoading: false,
    user: currentAccount.fullName === null ? null : {
      user_id: "11111111-1111-4111-8111-111111111111",
      tenant_id: "22222222-2222-4222-8222-222222222222",
      full_name: currentAccount.fullName,
    },
  }),
}));

vi.mock("@copilotkit/react-core/v2", () => ({
  CopilotChatToolCallsView: () => <div data-testid="sdk-native-tool-calls" />,
  CopilotChatAssistantMessage: ({ message, additionalToolbarItems, isRunning, isLatest, toolbarVisible, toolCallsView: ToolCallsView, ...rest }: {
    message: { id: string; content: string }; additionalToolbarItems?: React.ReactNode;
    isRunning?: boolean; isLatest?: boolean; toolbarVisible?: boolean;
    toolCallsView?: React.ComponentType<{ message: { id: string; content: string } }>;
    [key: string]: unknown;
  }) => {
    nativeProps.assistant(rest);
    return <>
    <div data-testid="sdk-default-assistant">{message.content}</div>
    {ToolCallsView && <ToolCallsView message={message} />}
    {toolbarVisible !== false && message.content.trim() && !(isRunning && isLatest) &&
      <div data-testid="copilot-assistant-toolbar"><button type="button">Copy</button>{additionalToolbarItems}</div>}
  </>;
  },
  CopilotChatUserMessage: ({ message, ...rest }: { message: { id: string; content: string }; [key: string]: unknown }) => {
    nativeProps.user(rest);
    return <div data-testid="sdk-default-user">{message.content}</div>;
  },
}));

import {
  CopilotChatAssistantMessage, CopilotChatUserMessage,
} from "@copilotkit/react-core/v2";
import {
  KarenCopilotAssistantMessage,
  KarenCopilotUserMessage,
  KarenCopilotUserSlot,
  KarenCopilotAssistantSlot,
  KarenVerifiedHistoryProvider,
  parseKarenVerifiedHistory,
} from "@/components/chat/copilotkit/KarenCopilotVerifiedHistory";

afterEach(() => {
  cleanup();
  nativeProps.assistant.mockClear();
  nativeProps.user.mockClear();
  currentAccount.fullName = "Zeus";
  vi.restoreAllMocks();
});

const messages = [
  { id: "user-1", role: "user" },
  { id: "assistant-1", role: "assistant" },
];
const clock = {
  schema_version: 1,
  presentation_id: "time-observed",
  component_type: "time.observation",
  evidence_ref: "clock-capability-1",
  data: { formatted: "2026-10-26 08:34", timezone: "America/Detroit" },
};
const timeEvent = {
  type: "CUSTOM", name: "karen.presentation.v1",
  messageId: "assistant-1", value: clock,
};
const receiptEvent = {
  type: "CUSTOM", name: "karen.execution_receipt.v1",
  messageId: "assistant-1", value: {
    actual_provider: "local", actual_model: "observed-model",
    response_source: "local_inference", fallback_level: 0,
  },
};
const integrityEvent = {
  type: "CUSTOM", name: "karen.response_integrity.v1",
  messageId: "assistant-1", value: { output_truncated: true },
};

function renderAssistant(events: unknown, id = "assistant-1", options: { content?: string; isRunning?: boolean; isLatest?: boolean; toolbarVisible?: boolean } = {}) {
  const parts = parseKarenVerifiedHistory(events, messages);
  const sdkProps = {
    ...options,
    message: { id, role: "assistant", content: options.content ?? "Saved canonical reply" },
  } as unknown as ComponentProps<typeof CopilotChatAssistantMessage>;
  return render(
    <KarenVerifiedHistoryProvider parts={parts}>
      <KarenCopilotAssistantMessage {...sdkProps} />
    </KarenVerifiedHistoryProvider>,
  );
}

describe("KCON-140: native CopilotKit speaker attribution", () => {
  it("labels user messages from the authenticated profile while keeping SDK content", () => {
    const message = { id: "user-1", role: "user", content: "Where am I from?" };
    render(
      <KarenCopilotUserMessage {...( { message } as unknown as ComponentProps<typeof CopilotChatUserMessage> )} />,
    );
    expect(screen.getByTestId("karen-copilot-user-speaker").textContent).toBe("Zeus");
    expect(screen.getByLabelText("User: Zeus")).toBeTruthy();
    expect(screen.getByTestId("sdk-default-user").textContent).toBe(message.content);
  });

  it("labels assistant messages Karen without changing saved text or evidence", () => {
    renderAssistant([timeEvent, receiptEvent]);
    expect(screen.getByTestId("karen-copilot-assistant-speaker").textContent).toBe("Karen");
    expect(screen.getByLabelText("Assistant: Karen")).toBeTruthy();
    expect(screen.getByTestId("sdk-default-assistant").textContent)
      .toBe("Saved canonical reply");
    expect(screen.getAllByTestId("karen-copilot-verified-part")).toHaveLength(2);
  });

  it("never invents another user's name when authenticated identity is missing", () => {
    currentAccount.fullName = null;
    render(
      <KarenCopilotUserMessage {...( {
        message: { id: "user-2", role: "user", content: "Unverified speaker" },
      } as unknown as ComponentProps<typeof CopilotChatUserMessage> )} />,
    );
    expect(screen.getByTestId("karen-copilot-user-speaker").textContent).toBe("You");
    expect(screen.queryByText("Zeus")).toBeNull();
  });

  it("retains SDK slot statics rather than replacing native toolbars or branch semantics", () => {
    expect(KarenCopilotUserSlot).toBe(KarenCopilotUserMessage);
    expect(KarenCopilotAssistantSlot).toBe(KarenCopilotAssistantMessage);
  });
});

describe("KUX-04: explicit native action boundary", () => {
  it("does not forward ungoverned native regeneration, feedback or duplicate speech controls", () => {
    const callback = vi.fn();
    const slot = () => <button type="button" onClick={callback}>Ungoverned action</button>;
    const supplied = {
      onRegenerate: callback, regenerateButton: slot,
      onThumbsUp: callback, thumbsUpButton: slot,
      onThumbsDown: callback, thumbsDownButton: slot,
      onReadAloud: callback, readAloudButton: slot,
    };
    render(
      <KarenVerifiedHistoryProvider parts={parseKarenVerifiedHistory([receiptEvent], messages)}>
        <KarenCopilotAssistantMessage {...({
          message: { id: "assistant-1", role: "assistant", content: "Immutable saved answer" },
          ...supplied,
        } as unknown as ComponentProps<typeof CopilotChatAssistantMessage>)} />
      </KarenVerifiedHistoryProvider>,
    );
    const forwarded = nativeProps.assistant.mock.calls.at(-1)?.[0];
    expect(forwarded).toBeDefined();
    for (const key of Object.keys(supplied)) expect(forwarded[key]).toBeUndefined();
    expect(screen.getByTestId("sdk-default-assistant").textContent).toBe("Immutable saved answer");
    expect(screen.getByRole("button", { name: "Copy" })).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Read Karen's reply aloud" })).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Response details" })).toBeTruthy();
    expect(callback).not.toHaveBeenCalled();
  });

  it("does not forward native edit or invented branch navigation for an existing user message", () => {
    const callback = vi.fn();
    const slot = () => <button type="button" onClick={callback}>Ungoverned edit</button>;
    const supplied = {
      onEditMessage: callback, editButton: slot, onSwitchToBranch: callback,
      branchNavigation: slot, branchIndex: 0, numberOfBranches: 3,
    };
    render(<KarenCopilotUserMessage {...({
      message: { id: "user-1", role: "user", content: "Immutable saved question" },
      ...supplied,
    } as unknown as ComponentProps<typeof CopilotChatUserMessage>)} />);
    const forwarded = nativeProps.user.mock.calls.at(-1)?.[0];
    expect(forwarded).toBeDefined();
    for (const key of Object.keys(supplied)) expect(forwarded[key]).toBeUndefined();
    expect(screen.getByTestId("sdk-default-user").textContent).toBe("Immutable saved question");
    expect(callback).not.toHaveBeenCalled();
  });
});

describe("KUX assistant action consolidation", () => {
  it("places verified rich content and notices between native tool calls and the single toolbar", () => {
    const citations = {
      type: "CUSTOM", name: "karen.verified_citations.v1", messageId: "assistant-1",
      value: { urls: ["https://example.com/source"] },
    };
    const fallback = { ...receiptEvent, value: { ...receiptEvent.value, fallback_level: 1 } };
    renderAssistant([integrityEvent, citations, fallback, timeEvent]);
    const order = [
      screen.getByTestId("sdk-default-assistant"),
      screen.getByTestId("sdk-native-tool-calls"),
      screen.getByTestId("karen-time-presentation"),
      screen.getByLabelText("Previously verified citations"),
      screen.getByTestId("karen-response-integrity"),
      screen.getByTestId("karen-execution-notice"),
      screen.getByTestId("copilot-assistant-toolbar"),
    ];
    for (let i = 1; i < order.length; i++) {
      expect(order[i - 1].compareDocumentPosition(order[i]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
    expect(screen.getAllByTestId("copilot-assistant-toolbar")).toHaveLength(1);
    expect(screen.getAllByTestId("karen-restored-execution-receipt")).toHaveLength(1);
    expect(screen.queryByRole("link")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show 1 source" }));
    expect(screen.getByRole("link", { name: "https://example.com/source" }).getAttribute("href"))
      .toBe("https://example.com/source");
  });

  it("discloses only the exact saved URLs, retains distinct queries and collapses without fetching", () => {
    const urls = ["https://example.org/path?item=1", "https://example.org/path?item=2"];
    renderAssistant([{ type: "CUSTOM", name: "karen.verified_citations.v1",
      messageId: "assistant-1", value: { urls } }]);
    const trigger = screen.getByRole("button", { name: "Show 2 sources" });
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("link")).toBeNull();
    fireEvent.click(trigger);
    expect(trigger.getAttribute("aria-expanded")).toBe("true");
    const links = screen.getAllByRole("link");
    expect(links.map(link => link.getAttribute("href"))).toEqual(urls);
    expect(links.map(link => link.getAttribute("aria-label"))).toEqual(urls);
    expect(links.every(link => link.getAttribute("rel") === "noopener noreferrer")).toBe(true);
    expect(screen.getByText(/Current availability is not verified/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Hide 2 sources" }));
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("rejects fragment-bearing citations before rendering a source disclosure", () => {
    expect(() => parseKarenVerifiedHistory([{
      type: "CUSTOM", name: "karen.verified_citations.v1", messageId: "assistant-1",
      value: { urls: ["https://example.org/path?item=1#ref"] },
    }], messages)).toThrow("Unsupported verified citations");
  });

  it("mounts one SDK toolbar with compact speech and receipt, without duplicate evidence", () => {
    renderAssistant([receiptEvent]);
    const toolbar = screen.getByTestId("copilot-assistant-toolbar");
    expect(toolbar.contains(screen.getByRole("button", { name: "Copy" }))).toBe(true);
    expect(toolbar.contains(screen.getByRole("button", { name: "Read Karen's reply aloud" }))).toBe(true);
    expect(toolbar.contains(screen.getByRole("button", { name: "Response details" }))).toBe(true);
    expect(screen.getAllByTestId("karen-restored-execution-receipt")).toHaveLength(1);
    expect(screen.queryByTestId("karen-execution-notice")).toBeNull();
  });

  it("discloses attested fallback and degradation without opening details", () => {
    renderAssistant([{ ...receiptEvent, value: { ...receiptEvent.value, fallback_level: 1, degraded_mode: true } }]);
    expect(screen.getByTestId("karen-execution-notice").textContent).toContain("Fallback and degraded execution");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it.each([
    { isRunning: true, isLatest: true },
    { content: "" },
    { toolbarVisible: false },
  ])("retains receipt access when the SDK toolbar is suppressed: %j", options => {
    renderAssistant([receiptEvent], "assistant-1", options);
    expect(screen.queryByTestId("copilot-assistant-toolbar")).toBeNull();
    expect(screen.queryByTestId("karen-assistant-speech")).toBeNull();
    const details = screen.getByTestId("karen-restored-execution-receipt");
    expect(details.tagName).toBe("DETAILS");
    expect(details.textContent).toContain("observed-model");
  });
});

describe("CK-07E3 CopilotKit v2 rich restoration in native message slot", () => {
  it("preserves SDK message and mounts the existing verified clock and execution receipt", () => {
    renderAssistant([timeEvent, receiptEvent, integrityEvent]);
    expect(screen.getByTestId("sdk-default-assistant").textContent)
      .toBe("Saved canonical reply");
    expect(screen.getByTestId("karen-time-presentation").textContent)
      .toContain("8:34 AM");
    expect(screen.queryByText("observed-model")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Response details" }));
    expect(screen.getByRole("dialog", { name: "Response details" }).textContent)
      .toContain("observed-model");
    expect(screen.getByTestId("karen-output-truncated").textContent)
      .toContain("incomplete");
    expect(screen.getAllByTestId("karen-copilot-verified-part")).toHaveLength(3);
  });

  it("does not attach another assistant message's canonical parts", () => {
    renderAssistant([timeEvent, receiptEvent], "unrelated-assistant");
    expect(screen.getByTestId("sdk-default-assistant")).toBeTruthy();
    expect(screen.queryByTestId("karen-time-presentation")).toBeNull();
    expect(screen.queryByTestId("karen-restored-execution-receipt")).toBeNull();
  });

  it("keeps plaintext compatibility without fabricating a receipt", () => {
    renderAssistant([]);
    expect(screen.getByTestId("sdk-default-assistant")).toBeTruthy();
    expect(screen.queryAllByTestId("karen-copilot-verified-part")).toHaveLength(0);
  });

  it.each([
    [{ ...timeEvent, messageId: "user-1" }],
    [{ ...timeEvent, messageId: "foreign-assistant" }],
    [{ ...timeEvent, value: { ...clock, evidence_ref: "" } }],
    [{ ...timeEvent, value: { ...clock, data: { formatted: "now", private: "leaked" } } }],
    [{ ...timeEvent, name: "karen.execute_tool" }],
    [{ type: "TOOL_CALL_START", name: "unsafe", messageId: "assistant-1", value: {} }],
    [{ ...receiptEvent, value: { ...receiptEvent.value, secret: "private" } }],
    [{ ...receiptEvent, value: { ...receiptEvent.value, actual_model: "" } }],
    [{ ...integrityEvent, value: { output_truncated: false, private_token: "x" } }],
    [timeEvent, timeEvent, timeEvent, timeEvent, timeEvent, timeEvent, timeEvent],
    [receiptEvent, receiptEvent],
    [integrityEvent, integrityEvent],
  ].map(events => ({ events })))("rejects the entire unsupported or forged replay set before SDK hydration", ({ events }) => {
    expect(() => parseKarenVerifiedHistory(events, messages)).toThrow();
  });

  it("refuses unsafe shape and invalid event collection size", () => {
    expect(() => parseKarenVerifiedHistory({ data: [] }, messages)).toThrow();
    expect(() => parseKarenVerifiedHistory(new Array(4001).fill(timeEvent), messages)).toThrow();
    expect(() => parseKarenVerifiedHistory([null], messages)).toThrow();
  });
});


it("restores only the verified historical attachment count", () => {
  const event = {
    type: "CUSTOM", name: "karen.verified_attachment_history.v1",
    messageId: "assistant-1", value: { user_message_id: "user-1", attachment_count: 2 },
  };
  renderAssistant([event]);
  expect(screen.getByLabelText("Historical attachments")).toBeTruthy();
  expect(screen.getByText("2 originally submitted with this turn.")).toBeTruthy();
  expect(screen.getByText(/Current file access is not verified/)).toBeTruthy();
  expect(() => parseKarenVerifiedHistory([event, event], messages)).toThrow();
  for (const value of [
    { ...event.value, attachment_count: 0 },
    { ...event.value, attachment_count: 13 },
    { ...event.value, attachment_count: 1.5 },
    { ...event.value, user_message_id: "assistant-1" },
    { ...event.value, user_message_id: "foreign" },
    { ...event.value, url: "https://example.com/private" },
  ]) {
    expect(() => parseKarenVerifiedHistory([{ ...event, value }], messages)).toThrow();
  }
  expect(() => parseKarenVerifiedHistory([event], [...messages].reverse())).toThrow();
});


const historicalThread = "11111111-1111-4111-8111-111111111111";
const historicalAssistant = "44444444-4444-4444-8444-444444444444";
const historicalEvent = {
  type: "CUSTOM", name: "karen.verified_attachment_history.v1",
  messageId: historicalAssistant, value: { user_message_id: "user-1", attachment_count: 2 },
};
const historicalResponse = { filename: "verified.txt", mime_type: "text/plain", size_bytes: 12, text: "private text" };
function historicalView(threadId = historicalThread) {
  const parts = parseKarenVerifiedHistory([historicalEvent], [
    { id: "user-1", role: "user" }, { id: historicalAssistant, role: "assistant" },
  ]);
  return <KarenVerifiedHistoryProvider parts={parts} conversationId={threadId}>
    <KarenCopilotAssistantMessage {...({ message: {
      id: historicalAssistant, role: "assistant", content: "Saved reply",
    } } as unknown as ComponentProps<typeof CopilotChatAssistantMessage>)} />
  </KarenVerifiedHistoryProvider>;
}

it("requires explicit read and validates preview before showing private text", async () => {
  attachmentRead.mockReset().mockResolvedValue(historicalResponse);
  render(historicalView());
  expect(attachmentRead).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Historical attachment"), { target: { value: "2" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview text" }));
  expect(await screen.findByText("private text")).toBeTruthy();
  expect(attachmentRead).toHaveBeenCalledWith(historicalThread, historicalAssistant, 2,
    expect.objectContaining({ revision: 1 }), expect.any(AbortSignal));
  fireEvent.click(screen.getByRole("button", { name: "Close preview" }));
  expect(screen.queryByText("private text")).toBeNull();
  attachmentRead.mockResolvedValue({ ...historicalResponse, storage_uri: "private URL" });
  fireEvent.click(screen.getByRole("button", { name: "Preview text" }));
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(screen.queryByText("private text")).toBeNull();
});

it("cancels pending reads across a thread switch and withholds late bytes", async () => {
  let complete: (value: unknown) => void = () => {};
  attachmentRead.mockReset().mockImplementation(() => new Promise(resolve => { complete = resolve; }));
  const view = render(historicalView());
  fireEvent.click(screen.getByRole("button", { name: "Preview text" }));
  const signal = attachmentRead.mock.calls[0][4] as AbortSignal;
  view.rerender(historicalView("22222222-2222-4222-8222-222222222222"));
  expect(signal.aborted).toBe(true);
  await act(async () => { complete(historicalResponse); });
  expect(screen.queryByText("private text")).toBeNull();
  await waitFor(() => expect((screen.getByRole("button", { name: "Preview text" }) as HTMLButtonElement).disabled).toBe(false));
});

it("never reuses preview bytes for download", async () => {
  attachmentRead.mockReset().mockResolvedValueOnce(historicalResponse).mockRejectedValueOnce(new Error("revoked"));
  render(historicalView());
  fireEvent.click(screen.getByRole("button", { name: "Preview text" }));
  expect(await screen.findByText("private text")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Download text" }));
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(attachmentRead).toHaveBeenCalledTimes(2);
  expect(screen.queryByText("private text")).toBeNull();
});


it("discards an open preview and cancels a read when the authenticated account is invalidated", async () => {
  attachmentRead.mockReset().mockResolvedValue(historicalResponse);
  render(historicalView());
  fireEvent.click(screen.getByRole("button", { name: "Preview text" }));
  expect(await screen.findByText("private text")).toBeTruthy();
  act(() => { window.dispatchEvent(new Event("karen:auth-invalidated")); });
  expect(screen.queryByText("private text")).toBeNull();
});
