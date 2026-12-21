import React from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  principal: { tenant_id: "tenant-A", user_id: "user-A" },
  authenticated: true,
  get: vi.fn(),
  post: vi.fn(),
  revision: 1,
}));

vi.mock("@/lib/useAuth", () => ({
  default: () => ({
    isAuthenticated: mocks.authenticated,
    isLoading: false,
    user: mocks.principal,
  }),
}));

vi.mock("@/lib/api", () => ({
  apiClient: {
    get: (...args: unknown[]) => mocks.get(...args),
    post: (...args: unknown[]) => mocks.post(...args),
    delete: vi.fn(),
    put: vi.fn(),
  },
  captureApiPrincipalScope: (tenant_id: string, user_id: string) =>
    mocks.authenticated && mocks.principal.tenant_id === tenant_id && mocks.principal.user_id === user_id
      ? { tenant_id, user_id, revision: mocks.revision } : null,
  isCurrentApiPrincipalScope: (scope: { tenant_id: string; user_id: string; revision: number }) =>
    mocks.authenticated && scope.revision === mocks.revision &&
      scope.tenant_id === mocks.principal.tenant_id && scope.user_id === mocks.principal.user_id,
}));

import TasksPage from "./TasksPage";
import JobsPage from "./JobsPage";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.authenticated = true;
  mocks.revision = 1;
  mocks.principal = { tenant_id: "tenant-A", user_id: "user-A" };
});

afterEach(cleanup);

describe("KARI OS task and job principal isolation", () => {
  it("rejects delayed previous-principal task and catalog results", async () => {
    const oldTasks = deferred<Array<{ id: string; name: string }>>();
    const nextTasks = deferred<Array<{ id: string; name: string }>>();
    let reads = 0;
    mocks.get.mockImplementation((path: string) => {
      if (path === "/api/tasks/") {
        reads += 1;
        return reads === 1 ? oldTasks.promise : nextTasks.promise;
      }
      if (path === "/api/agent-runtime/catalog") return Promise.resolve({ agents: [] });
      throw new Error("Unexpected task URL: " + path);
    });
    const view = render(<TasksPage />);
    await waitFor(() => expect(reads).toBe(1));

    mocks.principal = { tenant_id: "tenant-B", user_id: "user-B" };
    view.rerender(<TasksPage />);
    await waitFor(() => expect(reads).toBe(2));

    await act(async () => { oldTasks.resolve([{ id: "old", name: "Account A task" }]); });
    expect(screen.queryByText("Account A task")).toBeNull();
    await act(async () => { nextTasks.resolve([{ id: "new", name: "Account B task" }]); });
    expect(await screen.findByText("Account B task")).toBeTruthy();
    expect(screen.queryByText("Account A task")).toBeNull();
  });

  it("fences duplicate task execution submissions and reads canonical status after response", async () => {
    const response = deferred<unknown>();
    let status = "Pending";
    mocks.get.mockImplementation((path: string) =>
      path === "/api/tasks/" ? Promise.resolve([{ id: "task-a", name: "Task A", status }])
        : Promise.resolve({ agents: [] }));
    mocks.post.mockReturnValue(response.promise);
    render(<TasksPage />);
    const run = await screen.findByRole("button", { name: "Run task Task A" });
    act(() => { fireEvent.click(run); fireEvent.click(run); });
    await waitFor(() => expect(mocks.post).toHaveBeenCalledTimes(1));
    expect(mocks.post).toHaveBeenCalledWith("/api/tasks/task-a/execute",
      { idempotency_key: expect.stringMatching(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i) }, {},
      { tenant_id: "tenant-A", user_id: "user-A", revision: 1 });
    expect((run as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("Execution request in progress. Waiting for the backend response.")).toBeTruthy();
    status = "ReviewRequired";
    await act(async () => { response.resolve({ status: "ReviewRequired" }); });
    expect(await screen.findByText("Awaiting verification")).toBeTruthy();
    expect(mocks.get).toHaveBeenCalledWith("/api/tasks/", { tenant_id: "tenant-A", user_id: "user-A", revision: 1 });
    expect((screen.getByRole("button", { name: "Run task Task A" }) as HTMLButtonElement).disabled).toBe(true);
    expect(mocks.post).toHaveBeenCalledTimes(1);
  });

  it("reconciles an uncertain execution response without automatically retrying", async () => {
    mocks.get.mockImplementation((path: string) =>
      path === "/api/tasks/" ? Promise.resolve([{ id: "task-a", name: "Task A", status: "Pending" }])
        : Promise.resolve({ agents: [] }));
    mocks.post.mockRejectedValue(new Error("private transport detail"));
    render(<TasksPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Run task Task A" }));
    expect(await screen.findByText(/execution request outcome could not be verified/)).toBeTruthy();
    expect(screen.queryByText(/private transport detail/)).toBeNull();
    expect(mocks.get.mock.calls.filter(([path]) => path === "/api/tasks/")).toHaveLength(2);
    expect(mocks.post).toHaveBeenCalledTimes(1);
  });

  it("reuses the original execution key on an explicit uncertain-response retry", async () => {
    mocks.get.mockImplementation((path: string) =>
      path === "/api/tasks/" ? Promise.resolve([{ id: "task-a", name: "Task A", status: "Pending" }])
        : Promise.resolve({ agents: [] }));
    mocks.post.mockRejectedValueOnce(new Error("response lost")).mockRejectedValueOnce({
      status: 409, details: { detail: { code: "execution_request_consumed" } },
    });
    render(<TasksPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Run task Task A" }));
    const retryName = "Retry same execution request";
    await waitFor(() => expect((screen.getByRole("button", { name: retryName }) as HTMLButtonElement).disabled).toBe(false));
    const original = mocks.post.mock.calls[0][1];
    fireEvent.click(screen.getByRole("button", { name: retryName }));
    await screen.findByText(/original execution request is already consumed/);
    expect(mocks.post).toHaveBeenCalledTimes(2);
    expect(mocks.post.mock.calls[1][1]).toEqual(original);
    expect(screen.queryByRole("button", { name: "Retry same execution request" })).toBeNull();
  });

  it("does not publish an earlier session's task execution response after reauthentication", async () => {
    const response = deferred<unknown>();
    mocks.get.mockImplementation((path: string) =>
      path === "/api/tasks/" ? Promise.resolve([{ id: "task-a", name: "Task A", status: "Pending" }])
        : Promise.resolve({ agents: [] }));
    mocks.post.mockReturnValue(response.promise);
    const view = render(<TasksPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Run task Task A" }));
    await waitFor(() => expect(mocks.post).toHaveBeenCalledTimes(1));
    mocks.revision += 1;
    view.rerender(<TasksPage />);
    await act(async () => { response.resolve({ status: "ReviewRequired" }); });
    expect(mocks.get.mock.calls.filter(([path]) => path === "/api/tasks/")).toHaveLength(1);
    expect(screen.queryByText("Awaiting verification")).toBeNull();
    expect(screen.queryByText(/execution request outcome could not be verified/)).toBeNull();
  });

  it("fences duplicate job requests and reconciles the canonical terminal status", async () => {
    const response = deferred<unknown>();
    let status = "Pending";
    mocks.get.mockImplementation((path: string) => path === "/api/automation/jobs/"
      ? Promise.resolve([{ id: "job-a", name: "Job A", description: "Owned", status }])
      : Promise.resolve([]));
    mocks.post.mockReturnValue(response.promise);
    render(<JobsPage />);
    const run = await screen.findByRole("button", { name: "Run job Job A" });
    act(() => { fireEvent.click(run); fireEvent.click(run); });
    await waitFor(() => expect(mocks.post).toHaveBeenCalledTimes(1));
    expect(mocks.post).toHaveBeenCalledWith("/api/automation/jobs/job-a/execute",
      { idempotency_key: expect.stringMatching(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i) }, {},
      { tenant_id: "tenant-A", user_id: "user-A", revision: 1 });
    expect((run as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("Execution request in progress. Waiting for the backend response.")).toBeTruthy();
    status = "Success";
    await act(async () => { response.resolve({ status: "Success" }); });
    await waitFor(() => expect(mocks.get).toHaveBeenCalledWith("/api/automation/jobs/",
      { tenant_id: "tenant-A", user_id: "user-A", revision: 1 }));
    await waitFor(() => expect((screen.getByRole("button", { name: "Run job Job A" }) as HTMLButtonElement).disabled).toBe(false));
    expect(mocks.post).toHaveBeenCalledTimes(1);
  });

  it("reuses the original job request key after an uncertain response", async () => {
    mocks.get.mockImplementation((path: string) => path === "/api/automation/jobs/"
      ? Promise.resolve([{ id: "job-a", name: "Job A", description: "Owned", status: "Pending" }])
      : Promise.resolve([]));
    mocks.post.mockReset();
    mocks.post.mockRejectedValueOnce(new Error("response lost")).mockRejectedValueOnce({
      status: 409, details: { detail: { code: "execution_request_consumed" } },
    });
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Run job Job A" }));
    const retryName = "Retry same job request";
    await waitFor(() => expect((screen.getByRole("button", { name: retryName }) as HTMLButtonElement).disabled).toBe(false));
    const original = mocks.post.mock.calls[0][1];
    fireEvent.click(screen.getByRole("button", { name: retryName }));
    await screen.findByText(/original job request is already consumed/);
    expect(mocks.post).toHaveBeenCalledTimes(2);
    expect(mocks.post.mock.calls[1][1]).toEqual(original);
    expect(screen.queryByRole("button", { name: retryName })).toBeNull();
  });

  it("does not offer an unattended run for a job with a server-reported human review step", async () => {
    mocks.get.mockImplementation((path: string) => path === "/api/automation/jobs/"
      ? Promise.resolve([{ id: "job-review", name: "Review job", description: "Owned", status: "Pending",
        tasks: [{ task_id: "task-a", name: "Review task", review_required: true }] }])
      : Promise.resolve([]));
    render(<JobsPage />);
    const run = await screen.findByRole("button", { name: "Run job Review job" });
    expect((run as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/this sequence cannot run unattended/)).toBeTruthy();
    fireEvent.click(run);
    expect(mocks.post).not.toHaveBeenCalled();
  });

  it("blocks an inline legacy sequence until its saved references are recovered", async () => {
    mocks.get.mockImplementation((path: string) => path === "/api/automation/jobs/"
      ? Promise.resolve([{ id: "job-legacy", name: "Legacy job", description: "Owned", status: "Pending",
        tasks: [{ task_id: null, name: "Unavailable task" }] }])
      : Promise.resolve([]));
    render(<JobsPage />);
    const run = await screen.findByRole("button", { name: "Run job Legacy job" });
    expect((run as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/needs its saved task references recovered/)).toBeTruthy();
    fireEvent.click(run);
    expect(mocks.post).not.toHaveBeenCalled();
  });

  it("does not retry when the backend rejects an unresolved sequence before admission", async () => {
    mocks.get.mockImplementation((path: string) => path === "/api/automation/jobs/"
      ? Promise.resolve([{ id: "job-a", name: "Job A", description: "Owned", status: "Pending" }])
      : Promise.resolve([]));
    mocks.post.mockReset();
    mocks.post.mockRejectedValueOnce({
      status: 409, details: { detail: { code: "job_reference_recovery_required" } },
    });
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Run job Job A" }));
    expect(await screen.findByText("Sequence not started: its saved task references must be recovered.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Retry same job request" })).toBeNull();
    expect(mocks.post).toHaveBeenCalledTimes(1);
  });

  it("reports a known machine verification failure without offering an uncertain-outcome retry", async () => {
    let status = "Pending";
    mocks.get.mockImplementation((path: string) => path === "/api/automation/jobs/"
      ? Promise.resolve([{ id: "job-a", name: "Job A", description: "Owned", status,
        last_acceptance_failure: status === "Failed" ? "JobVerificationFailed" : null }])
      : Promise.resolve([]));
    mocks.post.mockReset();
    mocks.post.mockImplementationOnce(async () => {
      status = "Failed";
      throw { status: 409, details: { detail: { code: "job_verification_failed" } } };
    });
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Run job Job A" }));
    expect(await screen.findByText(/Sequence stopped: required machine verification failed/)).toBeTruthy();
    expect(await screen.findByText(/Last run stopped at a failed machine output check/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Retry same job request" })).toBeNull();
    expect(mocks.post).toHaveBeenCalledTimes(1);
  });

  it("shows recorded interrupted step evidence and blocks restart", async () => {
    mocks.get.mockImplementation((path: string) => {
      if (path === "/api/automation/jobs/") return Promise.resolve([
        { id: "job-a", name: "Job A", description: "Owned", status: "Running" },
      ]);
      if (path.endsWith("/interruption-evidence")) return Promise.resolve({
        job_id: "job-a", state: "expired_unreconciled", coverage: "current_claim_only",
        observed_at: "2026-12-03T17:00:00Z", independently_verified: false,
        steps: [{ step_index: 0, state: "runtime_completed", runtime_status: "ok" },
          { step_index: 1, state: "dispatch_without_result", runtime_status: null }],
      });
      return Promise.resolve([]);
    });
    render(<JobsPage />);
    expect((await screen.findByRole("button", { name: "Run job Job A" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Inspect execution evidence" }));
    expect(await screen.findByText("Execution lease expired; reconciliation required")).toBeTruthy();
    expect(screen.getByText("Step 2: Dispatch recorded; outcome unknown")).toBeTruthy();
    expect(mocks.get).toHaveBeenCalledWith("/api/automation/jobs/job-a/interruption-evidence",
      { tenant_id: "tenant-A", user_id: "user-A", revision: 1 });
    expect(mocks.post).not.toHaveBeenCalled();
  });

  it("abandons only after explicit confirmation and keeps execution blocked", async () => {
    let status = "Running";
    const revision = "a".repeat(64);
    mocks.get.mockImplementation((path: string) => {
      if (path === "/api/automation/jobs/") return Promise.resolve([
        { id: "job-a", name: "Job A", description: "Owned", status },
      ]);
      if (path.endsWith("/interruption-evidence")) return Promise.resolve({
        job_id: "job-a", state: status === "Abandoned" ? "abandoned" : "expired_unreconciled",
        coverage: status === "Abandoned" ? "abandoned_attempt" : "current_claim_only",
        observed_at: "2026-12-03T17:00:00Z", independently_verified: false,
        reconciliation_revision: status === "Abandoned" ? null : revision,
        steps: [{ step_index: 0, state: "dispatch_without_result", runtime_status: null }],
      });
      return Promise.resolve([]);
    });
    mocks.post.mockImplementation(async (path: string) => {
      expect(path).toBe("/api/automation/jobs/job-a/abandon-interruption");
      status = "Abandoned";
      return { status };
    });
    const confirmation = vi.spyOn(window, "confirm").mockReturnValue(false);
    try {
      render(<JobsPage />);
      fireEvent.click(await screen.findByRole("button", { name: "Inspect execution evidence" }));
      const abandon = await screen.findByRole("button", { name: "Abandon interrupted attempt" });
      fireEvent.click(abandon);
      expect(mocks.post).not.toHaveBeenCalled();
      confirmation.mockReturnValue(true);
      fireEvent.click(abandon);
      await screen.findByText("Interrupted attempt abandoned; external effects unverified");
      expect(mocks.post).toHaveBeenCalledTimes(1);
      expect(mocks.post).toHaveBeenCalledWith("/api/automation/jobs/job-a/abandon-interruption",
        { expected_revision: revision, acknowledge_unknown_effects: true }, {},
        { tenant_id: "tenant-A", user_id: "user-A", revision: 1 });
      expect((screen.getByRole("button", { name: "Run job Job A" }) as HTMLButtonElement).disabled).toBe(true);
      expect(screen.queryByRole("button", { name: "Abandon interrupted attempt" })).toBeNull();
    } finally {
      confirmation.mockRestore();
    }
  });

  it("does not refresh or publish a previous session's job result", async () => {
    const response = deferred<unknown>();
    mocks.get.mockImplementation((path: string) => path === "/api/automation/jobs/"
      ? Promise.resolve([{ id: "job-a", name: "Job A", description: "Owned", status: "Pending" }])
      : Promise.resolve([]));
    mocks.post.mockReturnValue(response.promise);
    const view = render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Run job Job A" }));
    await waitFor(() => expect(mocks.post).toHaveBeenCalledTimes(1));
    mocks.revision += 1;
    view.rerender(<JobsPage />);
    await act(async () => { response.resolve({ status: "Success" }); });
    expect(mocks.get.mock.calls.filter(([path]) => path === "/api/automation/jobs/")).toHaveLength(1);
    expect(screen.queryByText(/job execution outcome is unverified/i)).toBeNull();
  });

  it("rejects delayed previous-principal jobs and task-selector results", async () => {
    const oldJobs = deferred<Array<{ id: string; name: string; description: string }>>();
    const nextJobs = deferred<Array<{ id: string; name: string; description: string }>>();
    const oldTasks = deferred<Array<{ id: string; name: string }>>();
    const nextTasks = deferred<Array<{ id: string; name: string }>>();
    let jobReads = 0;
    let taskReads = 0;
    mocks.get.mockImplementation((path: string) => {
      if (path === "/api/automation/jobs/") {
        jobReads += 1;
        return jobReads === 1 ? oldJobs.promise : nextJobs.promise;
      }
      if (path === "/api/tasks/") {
        taskReads += 1;
        return taskReads === 1 ? oldTasks.promise : nextTasks.promise;
      }
      throw new Error("Unexpected job URL: " + path);
    });
    const view = render(<JobsPage />);
    await waitFor(() => expect(jobReads).toBe(1));
    await waitFor(() => expect(taskReads).toBe(1));

    mocks.principal = { tenant_id: "tenant-B", user_id: "user-B" };
    view.rerender(<JobsPage />);
    await waitFor(() => expect(jobReads).toBe(2));
    await waitFor(() => expect(taskReads).toBe(2));

    await act(async () => {
      oldJobs.resolve([{ id: "old", name: "Account A job", description: "Old only" }]);
      oldTasks.resolve([{ id: "old", name: "Account A selector task" }]);
    });
    expect(screen.queryByText("Account A job")).toBeNull();
    expect(screen.queryByText("Account A selector task")).toBeNull();
    await act(async () => {
      nextJobs.resolve([{ id: "next", name: "Account B job", description: "Current only" }]);
      nextTasks.resolve([{ id: "next", name: "Account B selector task" }]);
    });
    expect(await screen.findByText("Account B job")).toBeTruthy();
    expect(screen.queryByText("Account A job")).toBeNull();
    expect(screen.queryByText("Account A selector task")).toBeNull();
  });
});
