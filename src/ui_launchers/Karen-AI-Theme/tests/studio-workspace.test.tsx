import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn() }));
vi.mock("@/lib/useAuth", () => ({
  default: () => ({ isAuthenticated: true, isLoading: false, user: { tenant_id: "tenant-1", user_id: "user-1" } }),
}));
vi.mock("@/lib/api", () => ({
  apiClient: {
    get: (...args: unknown[]) => api.get(...args),
    post: (...args: unknown[]) => api.post(...args),
    put: (...args: unknown[]) => api.put(...args),
  },
  captureApiPrincipalScope: () => null,
  isCurrentApiPrincipalScope: () => false,
}));

import JobsPage from "@/components/automation/JobsPage";
import { buildStudioProjection, StudioGraphCanvas } from "@/components/automation/StudioGraphCanvas";
import type { WorkflowTask } from "@/components/automation/JobWorkflowCanvas";
import { fetchAutomationProviders } from "@/components/automation/providerContracts";

beforeEach(() => {
  vi.clearAllMocks();
});
afterEach(cleanup);

describe("KAS-UX-01 StudioGraphCanvas & provider contracts", () => {
  it("renders @xyflow/react spatial nodes with honest projection badges", () => {
    render(
      <StudioGraphCanvas
        tasks={[
          { id: "t1", name: "Research", primaryAgent: "research" },
          { id: "t2", name: "Synthesize", inputs: [{ name: "notes", type: "string", source: { step: 0, field: "answer" } }] },
        ]}
        selectedIndex={0}
        readOnly
        supportsGraphPositions={false}
      />
    );
    expect(screen.getByTestId("studio-graph-canvas")).toBeTruthy();
    expect(screen.getByText("Ordered sequence projection")).toBeTruthy();
    expect(screen.getByText("Read-only inspection")).toBeTruthy();
  });

  it("classifies 403 default-tenant responses as denied without spinning", async () => {
    api.get.mockRejectedValueOnce(Object.assign(new Error("explicit_tenant_required"), { status: 403 }));
    const result = await fetchAutomationProviders();
    expect(result.status).toBe("denied");
  });

  it("renders provider identity without switching controls and opens saved jobs read-only", async () => {
    api.get.mockImplementation((path: string) => {
      if (path === "/api/automation/providers") {
        return Promise.resolve({
          selection: {
            tenant_id: "tenant-1",
            task_provider_id: "karen-tasks",
            workflow_provider_id: "karen-jobs",
            scheduler_provider_id: "karen-scheduler",
            editor_id: "karen-studio",
            revision: 1,
          },
          providers: [
            {
              provider_id: "karen-tasks",
              kind: "task_management",
              display_name: "Karen Tasks",
              deployment: "builtin",
              first_party: true,
              enabled: true,
              status: "active",
              capabilities: { supports_read: true },
            },
            {
              provider_id: "karen-jobs",
              kind: "workflow_automation",
              display_name: "Karen Jobs",
              deployment: "builtin",
              first_party: true,
              enabled: true,
              status: "active",
              capabilities: {
                supports_create: true,
                supports_read: true,
                supports_edit: false,
                supports_typed_bindings: false,
                supports_conditional_branching: false,
                supports_graph_positions: false,
              },
            },
          ],
        });
      }
      if (path === "/api/tasks/") return Promise.resolve([{ id: "t1", name: "Research" }]);
      if (path === "/api/automation/stats/") return Promise.resolve({ conditionContractsQualified: true });
      return Promise.resolve([{ id: "job-1", name: "Morning Briefing", description: "Daily", tasks: [{ task_id: "t1", name: "Research" }] }]);
    });

    render(<JobsPage />);
    expect(await screen.findByText("Tasks: Karen Tasks", undefined, { timeout: 3000 })).toBeTruthy();
    expect(screen.getByText("Workflows: Karen Jobs")).toBeTruthy();
    // No persistence-implying provider switcher control in KAS-UX-01
    expect(screen.queryByRole("combobox", { name: /provider/i })).toBeNull();

    // Provider declared supports_typed_bindings: false -> step inspector reflects that
    fireEvent.click(screen.getByRole("button", { name: "Add Research" }));
    fireEvent.click(screen.getByRole("button", { name: "Step 1: Research" }));
    expect(screen.getByText("Typed step input bindings are not supported by the active provider.")).toBeTruthy();

    // Open saved job read-only in Studio
    fireEvent.click(screen.getByRole("button", { name: "Open Morning Briefing in Studio" }));
    await waitFor(() => {
      expect(screen.getByText(/Read-only workflow/)).toBeTruthy();
    });
  });

  it("edits a saved job in place with expected_revision and surfaces 409 conflicts", async () => {
    api.get.mockImplementation((path: string) => {
      if (path === "/api/automation/providers") {
        return Promise.resolve({
          selection: {
            tenant_id: "tenant-1",
            task_provider_id: "karen-tasks",
            workflow_provider_id: "karen-jobs",
            scheduler_provider_id: "karen-scheduler",
            editor_id: "karen-studio",
            revision: 1,
          },
          providers: [
            {
              provider_id: "karen-tasks",
              kind: "task_management",
              display_name: "Karen Tasks",
              deployment: "builtin",
              first_party: true,
              enabled: true,
              status: "active",
              capabilities: { supports_read: true },
            },
            {
              provider_id: "karen-jobs",
              kind: "workflow_automation",
              display_name: "Karen Jobs",
              deployment: "builtin",
              first_party: true,
              enabled: true,
              status: "active",
              capabilities: {
                supports_create: true,
                supports_read: true,
                supports_edit: true,
                supports_typed_bindings: true,
                supports_conditional_branching: true,
                supports_graph_positions: false,
              },
            },
          ],
        });
      }
      if (path === "/api/tasks/") return Promise.resolve([{ id: "t1", name: "Research" }]);
      if (path === "/api/automation/stats/") return Promise.resolve({ conditionContractsQualified: true });
      return Promise.resolve([
        {
          id: "job-1",
          name: "Morning Briefing",
          description: "Daily",
          revision: "rev-abc123",
          status: "Pending",
          tasks: [{ task_id: "t1", name: "Research" }],
        },
      ]);
    });
    api.put.mockRejectedValueOnce(Object.assign(new Error("409 conflict"), { status: 409 }));

    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Open Morning Briefing in Studio" }));
    expect(await screen.findByText("Revision rev-abc123")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Job name"), { target: { value: "Updated Briefing" } });
    expect(screen.getByText("Unsaved changes")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => {
      expect(api.put).toHaveBeenCalledWith(
        "/api/automation/jobs/job-1",
        expect.objectContaining({
          name: "Updated Briefing",
          expected_revision: "rev-abc123",
        })
      );
      expect(screen.getByText("Revision conflict")).toBeTruthy();
    });
  });
});

describe("KAS-UX-03 truthful conditional projection", () => {
  const projectionTasks: WorkflowTask[] = [
    { id: "t1", name: "Research" },
    { id: "t2", name: "Verify", when: { source_step: 0, field: "verified", equals: true }, else_task_id: "hold" },
    { id: "t3", name: "Publish" },
  ];
  const libraryById = new Map([["hold", { id: "hold", name: "Hold for review" }]]);
  const project = (tasks: WorkflowTask[]) =>
    buildStudioProjection(tasks, {
      selectedIndex: -1,
      readOnly: false,
      supportsGraphPositions: false,
      libraryById,
    });

  it("keeps the sequence chain through conditional slots: the runtime runs every slot in index order", () => {
    const { edges } = project(projectionTasks);
    const pairs = edges.map(edge => `${edge.source}->${edge.target}`);
    expect(pairs).toContain("step-0->step-1");
    expect(pairs).toContain("step-1->step-2");
  });

  it("represents both outcomes: the if decision edge and the otherwise definition on the slot node", () => {
    const { nodes, edges } = project(projectionTasks);
    const decision = edges.find(edge => edge.id === "cond-0-1");
    expect(decision?.label).toBe("if verified = true");
    expect(decision?.style?.strokeDasharray).toBe("6 3");
    expect(decision?.animated).toBeUndefined();
    const verifyNode = nodes.find(node => node.id === "step-1");
    expect(verifyNode?.data.conditionSummary).toContain("If step 1 · verified = true");
    expect(verifyNode?.data.alternateSummary).toBe("Hold for review");
  });

  it("wires non-adjacent condition sources without breaking ordered control flow", () => {
    const { edges } = project([
      { id: "t1", name: "Research" },
      { id: "t2", name: "Draft" },
      { id: "t3", name: "Verify", when: { source_step: 0, field: "verified", equals: true }, else_task_id: "hold" },
      { id: "t4", name: "Publish" },
    ]);
    const pairs = edges.map(edge => `${edge.source}->${edge.target}`);
    // The decision dependency spans from the source step two slots back...
    expect(pairs).toContain("step-0->step-2");
    // ...while ordered control flow stays complete through every slot.
    expect(pairs).toContain("step-0->step-1");
    expect(pairs).toContain("step-1->step-2");
    expect(pairs).toContain("step-2->step-3");
    const decision = edges.find(edge => edge.id === "cond-0-2");
    expect(decision?.label).toBe("if verified = true");
    expect(decision?.style?.strokeDasharray).toBe("6 3");
    expect(decision?.animated).toBeUndefined();
  });

  it("names dangling or missing alternates honestly", () => {
    const dangling = project([
      { id: "t1", name: "Research" },
      { id: "t2", name: "Verify", when: { source_step: 0, field: "verified", equals: true }, else_task_id: "gone" },
    ]);
    expect(dangling.nodes[1].data.alternateSummary).toBe("Unavailable task");
    const missing = project([
      { id: "t1", name: "Research" },
      { id: "t2", name: "Verify", when: { source_step: 0, field: "verified", equals: true } },
    ]);
    expect(missing.nodes[1].data.alternateSummary).toBe("Choose a task");
    const unconditional = project([{ id: "t1", name: "Research" }]);
    expect(unconditional.nodes[0].data.alternateSummary).toBeUndefined();
  });

  it("never animates static definitions and keeps binding edges dotted", () => {
    const { edges } = project([
      { id: "t1", name: "Research" },
      { id: "t2", name: "Synthesize", inputs: [{ name: "notes", type: "string", source: { step: 0, field: "answer" } }] },
    ]);
    expect(edges.every(edge => !edge.animated)).toBe(true);
    const binding = edges.find(edge => edge.id?.startsWith("bind-"));
    expect(binding?.style?.strokeDasharray).toBe("2 4");
    expect(binding?.label).toBe("notes");
  });

  it("declares honest first-paint dimensions that measured sizes supersede", () => {
    const { nodes } = project(projectionTasks);
    // Declared dimensions mirror the node CSS (w-[224px], min-h-[80px]) so the
    // first paint renders nodes visible; @xyflow/system's getNodeDimensions
    // prioritizes node.measured, which the ResizeObserver refreshes from the
    // rendered node — edges align with real content, not the estimate.
    expect(nodes.every(node => node.width === 224 && node.height === 80)).toBe(true);
  });

  it("keeps node DOM consistent with the declared estimate", () => {
    render(<StudioGraphCanvas tasks={[{ id: "t1", name: "Research" }]} selectedIndex={-1} />);
    const button = document.querySelector('button[aria-label^="Step"]') as HTMLElement | null;
    expect(button?.className).toContain("w-[224px]");
    expect(button?.className).toContain("min-h-[80px]");
  });

  it("keeps one sizing authority: the canvas container carries no inline sizing", () => {
    render(<StudioGraphCanvas tasks={[]} selectedIndex={-1} />);
    const canvas = screen.getByTestId("studio-graph-canvas") as HTMLElement;
    expect(canvas.style.height).toBe("");
    expect(canvas.style.width).toBe("");
    expect(canvas.style.minHeight).toBe("");
    expect(canvas.className).toContain("h-[520px]");
    expect(canvas.className).toContain("lg:h-[calc(100vh-18rem)]");
  });

  it("renders ports as non-interactive anchors while connections are disabled", () => {
    render(<StudioGraphCanvas tasks={[{ id: "t1", name: "Research" }]} selectedIndex={-1} />);
    const handles = document.querySelectorAll(".react-flow__handle");
    expect(handles.length).toBeGreaterThan(0);
    handles.forEach(handle => expect(handle.getAttribute("aria-hidden")).toBe("true"));
  });

  it("focuses the selected step button when selection changes from outside the canvas", () => {
    const view = render(<StudioGraphCanvas tasks={[{ id: "t1", name: "Research" }]} selectedIndex={-1} />);
    view.rerender(<StudioGraphCanvas tasks={[{ id: "t1", name: "Research" }]} selectedIndex={0} />);
    expect(document.activeElement?.getAttribute("aria-label")).toBe("Step 1: Research");
  });

  it("surfaces the sequential-conditions legend chip for conditional workflows", () => {
    const conditional = render(<StudioGraphCanvas tasks={projectionTasks} selectedIndex={-1} />);
    expect(screen.getByText(/Conditions choose the step.s task · order stays sequential/)).toBeTruthy();
    conditional.unmount();
    render(<StudioGraphCanvas tasks={[{ id: "t1", name: "Research" }]} selectedIndex={-1} />);
    expect(screen.queryByText(/Conditions choose the step.s task/)).toBeNull();
  });

  it("shows the alternate task on the slot node and selects conditional steps", () => {
    const onSelect = vi.fn();
    render(
      <StudioGraphCanvas
        tasks={projectionTasks}
        selectedIndex={-1}
        onSelectStep={onSelect}
        libraryById={libraryById}
      />
    );
    // The alternate outcome is visible in the projection itself.
    expect(screen.getByText("Otherwise · Hold for review")).toBeTruthy();
    // Selecting the conditional slot routes through step selection.
    fireEvent.click(screen.getByRole("button", { name: "Step 2: Verify" }));
    expect(onSelect).toHaveBeenCalledWith(1);
  });
});
