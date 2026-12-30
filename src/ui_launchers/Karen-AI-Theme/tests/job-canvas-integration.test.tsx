import { discoveryFixture } from "./studioDiscoveryFixture";
import React from "react";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), principal: "A" }));
vi.mock("@/lib/useAuth", () => ({
  default: () => ({ isAuthenticated: true, isLoading: false, user: { tenant_id: "tenant", user_id: api.principal } }),
}));
vi.mock("@/lib/api", () => ({
  apiClient: { get: (...args: unknown[]) => args[0] === "/api/automation/providers/capabilities" ? Promise.resolve(discoveryFixture) : api.get(...args), post: (...args: unknown[]) => api.post(...args) },
  captureApiPrincipalScope: () => ({ tenant_id: "tenant", user_id: api.principal, revision: 1 }),
  isCurrentApiPrincipalScope: (scope: { user_id: string }) => scope.user_id === api.principal,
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
    }, {}, { tenant_id: "tenant", user_id: "A", revision: 1 }));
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
  }), {}, { tenant_id: "tenant", user_id: "A", revision: 1 }));
});

it("saves typed input bindings with the job definition", async () => {
  render(<JobsPage />);
  fireEvent.click(await screen.findByRole("button", { name: "Add Research" }));
  fireEvent.click(screen.getByRole("button", { name: "Add Write" }));
  const inspector = within(screen.getByLabelText("Step inspector"));
  fireEvent.click(inspector.getByRole("button", { name: "Add input" }));
  fireEvent.change(inspector.getByLabelText("Bind from step"), { target: { value: "0" } });
  fireEvent.change(inspector.getByLabelText("Step output"), { target: { value: "answer" } });
  fireEvent.change(inspector.getByLabelText("Input name"), { target: { value: "topic" } });
  fireEvent.click(inspector.getByRole("button", { name: "Save input" }));
  fireEvent.change(screen.getByLabelText("Job name"), { target: { value: "Briefing" } });
  fireEvent.change(screen.getByLabelText("Description"), { target: { value: "Daily research" } });
  fireEvent.click(screen.getByRole("button", { name: "Save job definition" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/automation/jobs/", expect.objectContaining({
    tasks: [
      { task_id: "research", instructions: undefined },
      { task_id: "write", instructions: undefined, inputs: [{
        name: "topic", type: "string", required: true, source: { step: 0, field: "answer" },
      }] },
    ],
  }), {}, { tenant_id: "tenant", user_id: "A", revision: 1 }));
});

it("shows the last run record with provenance, full deliverables and honest outcomes", async () => {
  api.get.mockImplementation((path: string) => Promise.resolve(
    path === "/api/tasks/"
      ? [{ id: "research", name: "Research" }]
      : path === "/api/automation/stats/"
        ? { conditionContractsQualified: true }
        : [{
          id: "job1", name: "Saved job", description: "Existing", status: "Failed",
          tasks: [{ task_id: "research", name: "Research" }],
          last_results: [{
            step: "Research", task_definition_id: "research", success: true, accepted: true,
            status: "degraded", degraded: true, degradation_reason: "provider_fallback",
            response: "Fallback briefing. " + "Detail line. ".repeat(60),
            actual_provider: "karen-local-engine", actual_model: "local-7b",
            source_count: 2, citation_count: 3,
            sources: [
              { title: "Briefing notes", url: "https://example.com/notes" },
              { title: "Archived report", url: "https://example.com/report" },
            ],
            machine_verification: { status: "not_configured", independently_verified: false },
            input_bindings: [],
          }, {
            step: "Write", success: false, accepted: false, status: "ok", response: null,
            degraded: false,
            machine_verification: { status: "failed", independently_verified: false, reason: "schema mismatch" },
            input_bindings: [{
              name: "topic", source_step: 0, field: "answer", type: "string",
              sha256: "a".repeat(64), bytes: 4210, required: true,
            }],
          }],
        }]));
  render(<JobsPage />);
  const card = await screen.findByText("Saved job");
  expect(card).toBeTruthy();
  expect(screen.getByText("Last run record")).toBeTruthy();
  expect(screen.getByText(/Runtime completion, schema verification and deliverable acceptance are separate outcomes/)).toBeTruthy();
  expect(screen.getByText(/A completed runtime step is not an accepted deliverable/)).toBeTruthy();
  // The answer is shown in full — no 600-character truncation of the deliverable.
  const fullAnswer = ("Fallback briefing. " + "Detail line. ".repeat(60)).trimEnd();
  const researchStep = screen.getByText(/Step 1: Research — accepted · degraded fallback \(provider_fallback\)/);
  expect(researchStep).toBeTruthy();
  fireEvent.click(researchStep);
  expect(screen.getByText("Provider · karen-local-engine · Model · local-7b")).toBeTruthy();
  expect(screen.getByText(fullAnswer)).toBeTruthy();
  expect(screen.getByText("Sources (2 recorded)")).toBeTruthy();
  expect(screen.getByText("Briefing notes — https://example.com/notes")).toBeTruthy();
  expect(screen.getByText("Citations recorded · 3")).toBeTruthy();
  const writeStep = screen.getByText(/Step 2: Write — unsuccessful · machine verification failed/);
  expect(writeStep).toBeTruthy();
  fireEvent.click(writeStep);
  expect(screen.getByText("No natural-language answer was returned for this step.")).toBeTruthy();
  // Steps without recorded provenance say so instead of inventing identities.
  expect(screen.getByText("Provider and model identities were not recorded for this step.")).toBeTruthy();
  expect(screen.getByText(/topic \(string\) ← step 1 · answer · 4210 bytes · sha256 aaaaaaaaaaaa/)).toBeTruthy();
  expect(screen.getByText("Verification · schema mismatch")).toBeTruthy();
});

it("filters discovered tasks without allowing an undiscovered task into a workflow", async () => {
  const original = api.get.getMockImplementation()!;
  api.get.mockImplementation((path: string, scope: unknown) => path === "/api/tasks/"
    ? Promise.resolve([{ id: "research", name: "Research" }, { id: "unknown", name: "Unavailable task" }])
    : original(path, scope));
  render(<JobsPage />);
  const filter = await screen.findByLabelText("Filter task availability");
  expect(screen.queryByRole("button", { name: "Add Unavailable task" })).toBeNull();
  fireEvent.change(filter, { target: { value: "blocked" } });
  expect(screen.getByText("Unavailable task")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Add Research" })).toBeNull();
  fireEvent.change(screen.getByLabelText("Search task library"), { target: { value: "Research" } });
  expect(screen.getByText("No matching tasks.")).toBeTruthy();
  fireEvent.change(filter, { target: { value: "available" } });
  expect(screen.getByRole("button", { name: "Add Research" })).toBeTruthy();
});
