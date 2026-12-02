import { describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("@copilotkit/react-core/v2", () => ({
  CopilotChatAssistantMessage: () => null,
  CopilotChatToolCallsView: () => null,
  CopilotChatUserMessage: () => null,
}));

import {
  KarenAutomationProposalCard,
  KarenAutomationReceiptCard,
  parseAutomationProposal,
  parseAutomationReceipt,
} from "./KarenAutomationCards";
import { parseKarenVerifiedHistory } from "./copilotkit/KarenCopilotVerifiedHistory";

const validProposal = (overrides: Record<string, unknown> = {}) => ({
  proposal_id: "prop_1234567890abcdef",
  title: "Daily Detroit news curation",
  objective: "Daily Detroit news curation",
  schedule_label: "Daily at 07:00 (America/Detroit)",
  schedule: "0 7 * * *",
  timezone_id: "America/Detroit",
  local_time: "07:00:00",
  agent: "researcher",
  required_capabilities: ["automation.create", "agent:researcher", "web.search"],
  web_search_required: true,
  web_search_available: false,
  status: "awaiting_confirmation",
  confirmed: false,
  persisted: false,
  ...overrides,
});

const validReceipt = (overrides: Record<string, unknown> = {}) => ({
  task_id: "task_abc123",
  cron_id: "cron_abc123",
  task_name: "Daily Detroit news curation",
  schedule: "0 7 * * *",
  next_run: "2026-12-03T12:00:00+00:00",
  timestamp_utc: "2026-12-03T12:00:00+00:00",
  timezone_id: "America/Detroit",
  local_time: "07:00:00",
  local_datetime: "2026-12-03T07:00:00-05:00",
  agent: "researcher",
  status: "scheduled",
  replayed: false,
  web_search_available: false,
  ...overrides,
});

describe("KarenAutomationCards", () => {
  it("renders awaiting-confirmation proposal card with offline web search disclosure", () => {
    const html = renderToStaticMarkup(
      <KarenAutomationProposalCard data={validProposal()} />,
    );
    expect(html).toContain('data-testid="karen-automation-proposal-card"');
    expect(html).toContain("Awaiting confirmation");
    expect(html).toContain("Daily Detroit news curation");
    expect(html).toContain("America/Detroit");
    expect(html).toContain("researcher");
    expect(html).toContain("Live web search is unavailable in strict local-only mode");
    expect(html).toContain("Persistence and scheduling are not yet confirmed");
  });

  it("renders scheduled receipt card with IDs and navigation buttons when callbacks provided", () => {
    const html = renderToStaticMarkup(
      <KarenAutomationReceiptCard
        data={validReceipt()}
        onOpenTasks={vi.fn()}
        onOpenCronJobs={vi.fn()}
      />,
    );
    expect(html).toContain('data-testid="karen-automation-receipt-card"');
    expect(html).toContain("Scheduled");
    expect(html).toContain("task_abc123");
    expect(html).toContain("cron_abc123");
    expect(html).toContain("Open Task Management");
    expect(html).toContain("Open Schedules");
    expect(html).toContain("Unavailable in local-only mode");
  });

  it("rejects malformed or forged automation proposal and receipt payloads", () => {
    expect(parseAutomationProposal(validProposal({ confirmed: true }))).toBeNull();
    expect(parseAutomationProposal(validProposal({ persisted: true }))).toBeNull();
    expect(parseAutomationProposal(validProposal({ status: "scheduled" }))).toBeNull();
    expect(parseAutomationProposal(validProposal({ agent: "bad agent/id" }))).toBeNull();
    expect(parseAutomationProposal({ ...validProposal(), extra: "nope" })).toBeNull();

    expect(parseAutomationReceipt(validReceipt({ task_id: "../bad" }))).toBeNull();
    expect(parseAutomationReceipt(validReceipt({ status: "running" }))).toBeNull();
    expect(parseAutomationReceipt(validReceipt({ replayed: "false" }))).toBeNull();
    expect(parseAutomationReceipt({ ...validReceipt(), extra: true })).toBeNull();
  });

  it("parses attested proposal and receipt custom events in verified conversation history", () => {
    const messages = [
      { id: "u1", role: "user" },
      { id: "a1", role: "assistant" },
      { id: "u2", role: "user" },
      { id: "a2", role: "assistant" },
    ];
    const parsed = parseKarenVerifiedHistory(
      [
        {
          type: "CUSTOM",
          name: "karen.automation_proposal.v1",
          messageId: "a1",
          value: validProposal(),
        },
        {
          type: "CUSTOM",
          name: "karen.automation_receipt.v1",
          messageId: "a2",
          value: validReceipt(),
        },
      ],
      messages,
    );
    expect(parsed.get("a1")?.some((part) => part.type === "automation_proposal")).toBe(true);
    expect(parsed.get("a2")?.some((part) => part.type === "automation_receipt")).toBe(true);
  });
});
