import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  currentUser: { tenant_id: "tenant-A", user_id: "user-A" },
  authenticated: true,
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  del: vi.fn(),
}));

vi.mock("@/lib/useAuth", () => ({
  default: () => ({
    isAuthenticated: mocks.authenticated,
    isLoading: false,
    user: mocks.currentUser,
  }),
}));

vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
      super(message);
      this.status = status;
    }
  },
  captureApiPrincipalScope: (tenant_id: string, user_id: string) => ({
    tenant_id,
    user_id,
    revision: 1,
  }),
  isCurrentApiPrincipalScope: () => true,
  apiClient: {
    get: (...args: unknown[]) => mocks.get(...args),
    post: (...args: unknown[]) => mocks.post(...args),
    put: (...args: unknown[]) => mocks.put(...args),
    delete: (...args: unknown[]) => mocks.del(...args),
  },
}));

import CronJobsPage, { type CronTargetAction } from "@/components/automation/CronJobsPage";
import TasksPage from "@/components/automation/TasksPage";

beforeEach(() => {
  vi.clearAllMocks();
  mocks.authenticated = true;
  mocks.currentUser = { tenant_id: "tenant-A", user_id: "user-A" };
});

afterEach(cleanup);

describe("CronJobsPage outcome integrity and actionable recovery", () => {
  it("separates occurrence, execution, and delivery facts and wires recovery actions for blocked briefings", async () => {
    const onReviewTarget = vi.fn<(target: CronTargetAction) => void>();
    const onInspectExecution = vi.fn<(target: CronTargetAction) => void>();

    mocks.get.mockImplementation((path: string) => {
      if (path === "/api/automation/cron") {
        return Promise.resolve([
          {
            id: "cron-jamaica",
            taskName: "Daily Jamaica News Briefing",
            schedule: "0 7 * * *",
            timezone_id: "America/Jamaica",
            local_time: "07:00:00",
            targetId: "task-jamaica",
            type: "Task",
            action: "execute",
            enabled: true,
            nextRun: "2026-03-03T12:00:00+00:00",
            last_scheduled_occurrence_at: "2026-03-02T12:00:00+00:00",
            last_run_at: "2026-03-01T12:00:00+00:00",
            last_successful_delivery_at: null,
            last_error: "blocked_awaiting_review: The previous deliverable is ready for review. The scheduled occurrence was skipped.",
            last_outcome: {
              status: "blocked",
              reason_code: "blocked_awaiting_review",
              summary: "The previous deliverable is ready for review. The scheduled occurrence was skipped.",
              correlation_id: "automation:00000000-0000-5000-8000-000000000001",
              target_status: "ReviewRequired",
            },
            current_blocker: {
              code: "blocked_awaiting_review",
              title: "Awaiting your review",
              summary: "The previous deliverable is ready for review. The scheduled occurrence was skipped.",
              recommended_action: "review_deliverable",
              correlation_id: "automation:00000000-0000-5000-8000-000000000001",
            },
            created_at: "2026-02-28T10:00:00+00:00",
          },
        ]);
      }
      if (path === "/api/tasks") {
        return Promise.resolve([
          {
            id: "task-jamaica",
            name: "Daily Jamaica News Briefing",
            status: "ReviewRequired",
            executionId: "11111111-1111-4111-8111-111111111111",
          },
        ]);
      }
      if (path === "/api/automation/jobs") {
        return Promise.resolve([]);
      }
      throw new Error("Unexpected URL " + path);
    });
    mocks.put.mockResolvedValue({ ok: true });

    render(
      <CronJobsPage
        onReviewTarget={onReviewTarget}
        onInspectExecution={onInspectExecution}
      />,
    );

    expect(await screen.findByText("Daily Jamaica News Briefing")).toBeTruthy();
    expect(screen.getByText(/Last scheduled occurrence:/i)).toBeTruthy();
    expect(screen.getByText(/Last actual execution:/i)).toBeTruthy();
    expect(screen.getByText(/Last successful delivery:/i)).toBeTruthy();
    expect(screen.getByText("None yet")).toBeTruthy();
    expect(screen.getByText(/Current blocker: Awaiting your review/i)).toBeTruthy();
    expect(
      screen.getByText(/The previous deliverable is ready for review\. The scheduled occurrence was skipped\./i),
    ).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /Review deliverable/i }));
    expect(onReviewTarget).toHaveBeenCalledWith({
      cronId: "cron-jamaica",
      type: "Task",
      targetId: "task-jamaica",
      taskName: "Daily Jamaica News Briefing",
    });

    fireEvent.click(screen.getByRole("button", { name: /View execution/i }));
    expect(onInspectExecution).toHaveBeenCalledWith({
      cronId: "cron-jamaica",
      type: "Task",
      targetId: "task-jamaica",
      taskName: "Daily Jamaica News Briefing",
    });

    fireEvent.click(screen.getByRole("button", { name: /Manage schedule/i }));
    expect(screen.getByText("America/Jamaica")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Pause schedule/i }));
    await waitFor(() =>
      expect(mocks.put).toHaveBeenCalledWith("/api/automation/cron/cron-jamaica/toggle", { enabled: false }),
    );
  });

  it("renders sanitized error references and never discloses raw legacy exception text", async () => {
    mocks.get.mockImplementation((path: string) => {
      if (path === "/api/automation/cron") {
        return Promise.resolve([
          {
            id: "cron-sanitized",
            taskName: "Sanitized Error Schedule",
            schedule: "0 8 * * *",
            targetId: "task-sanitized",
            type: "Task",
            enabled: true,
            nextRun: "2026-03-03T13:00:00+00:00",
            last_scheduled_occurrence_at: "2026-03-02T13:00:00+00:00",
            last_run_at: null,
            last_successful_delivery_at: null,
            current_blocker: {
              code: "scheduled_dispatch_failed",
              title: "Dispatch error",
              summary: "The scheduled occurrence could not be dispatched due to an internal error.",
              recommended_action: "inspect_execution",
              correlation_id: "cronerr_abc123def456",
            },
            created_at: "2026-03-01T00:00:00+00:00",
          },
          {
            id: "cron-legacy-raw",
            taskName: "Legacy Raw Error Schedule",
            schedule: "0 9 * * *",
            targetId: "task-legacy",
            type: "Task",
            enabled: true,
            nextRun: "2026-03-03T14:00:00+00:00",
            last_run_at: null,
            last_error: "OperationalError: psycopg2 password failed for host 10.0.1.5",
            created_at: "2026-03-01T00:00:00+00:00",
          },
        ]);
      }
      if (path === "/api/tasks" || path === "/api/automation/jobs") {
        return Promise.resolve([]);
      }
      throw new Error("Unexpected URL " + path);
    });

    render(<CronJobsPage />);

    expect(await screen.findByText("Sanitized Error Schedule")).toBeTruthy();
    expect(screen.getByText("Reference: cronerr_abc123def456")).toBeTruthy();
    expect(screen.getByText("Legacy Raw Error Schedule")).toBeTruthy();
    expect(screen.queryByText(/psycopg2/i)).toBeNull();
    expect(screen.queryByText(/password/i)).toBeNull();
    expect(screen.queryByText(/10\.0\.1\.5/)).toBeNull();
    expect(screen.getAllByText(/Current blocker: Dispatch error/i).length).toBe(2);
    expect(screen.getAllByText("Not executed yet").length).toBe(2);
  });

  it("focuses the targeted task in TasksPage when routed from a blocked schedule recovery action", async () => {
    mocks.get.mockImplementation((path: string) => {
      if (path === "/api/tasks" || path === "/api/tasks/") {
        return Promise.resolve([
          {
            id: "task-jamaica",
            name: "Daily Jamaica News Briefing",
            description: "Summarize daily Jamaica news.",
            primaryAgent: "medusa.researcher",
            status: "ReviewRequired",
            executionId: "11111111-1111-4111-8111-111111111111",
            resultReceipt: {
              answer_text: "Jamaica daily news summary.",
              answer_truncated: false,
              source_refs_truncated: false,
              artifact_count: 0,
              attachment_count: 0,
              source_count: 0,
              sources: [],
            },
          },
        ]);
      }
      if (path === "/api/agent-runtime/catalog") {
        return Promise.resolve({ agents: [{ agent_id: "medusa.researcher", name: "Researcher" }] });
      }
      if (path.includes("/tool-receipts")) {
        return Promise.resolve([]);
      }
      throw new Error("Unexpected URL " + path);
    });

    const { container } = render(
      <TasksPage
        focusedTaskIntent={{ taskId: "task-jamaica", mode: "review", nonce: 1 }}
      />,
    );

    expect(await screen.findByText("Daily Jamaica News Briefing")).toBeTruthy();
    expect(screen.getByText("Result awaiting your review")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Verify completion/i })).toBeTruthy();
    await waitFor(() => {
      expect(container.querySelector('[data-focused-task="true"]')).not.toBeNull();
    });
  });

  it("never fabricates schedule delivery timestamps from an unrelated manual task review", async () => {
    mocks.get.mockImplementation((path: string) => {
      if (path === "/api/automation/cron") {
        return Promise.resolve([
          {
            id: "cron-paused-never-ran",
            taskName: "Paused Briefing Schedule",
            schedule: "0 7 * * *",
            targetId: "task-manual-approved",
            type: "Task",
            enabled: false,
            nextRun: "Disabled",
            last_scheduled_occurrence_at: null,
            last_run_at: null,
            last_successful_delivery_at: null,
            created_at: "2026-03-01T00:00:00+00:00",
          },
        ]);
      }
      if (path === "/api/tasks") {
        return Promise.resolve([
          {
            id: "task-manual-approved",
            name: "Paused Briefing Schedule",
            status: "Success",
            reviewedAt: "2026-03-02T14:00:00+00:00",
          },
        ]);
      }
      if (path === "/api/automation/jobs") {
        return Promise.resolve([]);
      }
      throw new Error("Unexpected URL " + path);
    });

    render(<CronJobsPage />);

    expect(await screen.findByText("Paused Briefing Schedule")).toBeTruthy();
    expect(screen.getByText("Not evaluated yet")).toBeTruthy();
    expect(screen.getByText("Not executed yet")).toBeTruthy();
    expect(screen.getByText("None yet")).toBeTruthy();
  });
});
