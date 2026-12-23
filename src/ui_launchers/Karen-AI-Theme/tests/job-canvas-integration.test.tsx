import React from "react";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), principal: "A" }));
vi.mock("@/lib/useAuth", () => ({
  default: () => ({ isAuthenticated: true, isLoading: false, user: { tenant_id: "tenant", user_id: api.principal } }),
}));
vi.mock("@/lib/api", () => ({
  apiClient: { get: (...args: unknown[]) => api.get(...args), post: (...args: unknown[]) => api.post(...args) },
  captureApiPrincipalScope: () => null,
  isCurrentApiPrincipalScope: () => false,
}));

import JobsPage from "@/components/automation/JobsPage";

beforeEach(async () => {
  await import("@/lib/api");
  vi.clearAllMocks();
  api.principal = "A";
  api.get.mockImplementation((path: string) => Promise.resolve(
    path === "/api/tasks/"
      ? [{ id: "research", name: "Research" }, { id: "write", name: "Write" }]
      : path === "/api/automation/stats/"
        ? { conditionContractsQualified: true }
        : [{ id: "job1", name: "Saved job", description: "Existing", tasks: [{ task_id: "research", name: "Research" }] }]));
  api.post.mockResolvedValue({ id: "new" });
});
afterEach(cleanup);

describe("Jobs canvas integration", () => {
  it("saves ordered task references and step overrides through the existing endpoint", async () => {
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Add Research" }));
    fireEvent.click(screen.getByRole("button", { name: "Add Write" }));
    fireEvent.change(screen.getByLabelText("Step instructions"), { target: { value: "Write briefly" } });
    fireEvent.change(screen.getByLabelText("Job name"), { target: { value: "Briefing" } });
    expect((screen.getByRole("button", { name: "Save job definition" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Description"), { target: { value: "Daily research" } });
    fireEvent.click(screen.getByRole("button", { name: "Save job definition" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/automation/jobs/", {
      name: "Briefing", description: "Daily research", trigger: "Manual Run",
      tasks: [{ task_id: "research", instructions: undefined }, { task_id: "write", instructions: "Write briefly" }],
    }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Step 2: Write" })).toBeNull());
  });

  it("opens saved workflows read-only", async () => {
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "View workflow Saved job" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Step 1: Research" }));
    expect((within(dialog).getByLabelText("Step instructions") as HTMLTextAreaElement).readOnly).toBe(true);
    expect(within(dialog).queryByRole("button", { name: "Remove" })).toBeNull();
  });

  it("hides conditional editing when the runtime reports no qualification", async () => {
    api.get.mockImplementation((path: string) => Promise.resolve(
      path === "/api/tasks/"
        ? [{ id: "research", name: "Research" }]
        : path === "/api/automation/stats/"
          ? { conditionContractsQualified: false }
          : [{ id: "job1", name: "Saved job", description: "Existing", tasks: [{ task_id: "research", name: "Research" }] }]));
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Add Research" }));
    expect(screen.queryByLabelText("Run condition")).toBeNull();
    expect(screen.getByText(/until the task runtime produces verified structured output/)).toBeTruthy();
  });
});

it("keeps each route's own instructions unless an override is explicitly saved", async () => {
  api.get.mockImplementation((path: string) => Promise.resolve(
    path === "/api/tasks/" ? [
      { id: "check", name: "Check", verificationContract: { schema: {
        required: ["ready"], properties: { ready: { type: "boolean" } },
      } } },
      { id: "write", name: "Write", primaryAgentInstructions: "Publish the report" },
      { id: "hold", name: "Hold", primaryAgentInstructions: "Request revisions", primaryAgent: "Reviewer" },
    ] : path === "/api/automation/stats/" ? { conditionContractsQualified: true } : []));
  render(<JobsPage />);
  fireEvent.click(await screen.findByRole("button", { name: "Add Check" }));
  fireEvent.click(screen.getByRole("button", { name: "Add Write" }));
  fireEvent.change(screen.getByLabelText("Job name"), { target: { value: "Briefing" } });
  fireEvent.change(screen.getByLabelText("Description"), { target: { value: "Prepare a report" } });
  fireEvent.change(await screen.findByLabelText("Run condition"), { target: { value: "0" } });
  const save = screen.getByRole("button", { name: "Save job definition" }) as HTMLButtonElement;
  expect(save.disabled).toBe(true);
  expect(screen.getByText(/Choose an available task/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Otherwise run"), { target: { value: "hold" } });
  expect(screen.getByText("Alternate agent · Reviewer")).toBeTruthy();
  expect(screen.getByText("Publish the report")).toBeTruthy();
  expect((screen.getByLabelText("Step instructions") as HTMLTextAreaElement).value).toBe("");
  fireEvent.change(screen.getByLabelText("Step instructions"), { target: { value: "Be concise" } });
  expect(screen.getByText("Your override applies to both tasks.")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Use task defaults" }));
  expect(save.disabled).toBe(false);
  fireEvent.click(save);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/automation/jobs/", expect.objectContaining({
    tasks: [{ task_id: "check", instructions: undefined }, {
      task_id: "write", instructions: undefined, else_task_id: "hold",
      when: { source_step: 0, field: "ready", equals: true },
    }],
  })));
});
