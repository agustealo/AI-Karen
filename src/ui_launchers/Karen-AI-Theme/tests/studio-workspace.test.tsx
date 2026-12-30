import { discoveryFixture } from "./studioDiscoveryFixture";
import "@testing-library/jest-dom/vitest";
import React from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn(),
  tenant: "tenant-1", principal: "user-1", revision: 1, signedIn: true, loading: false,
}));
type TestScope = { tenant_id: string; user_id: string; revision: number };
const currentScope = (): TestScope => ({
  tenant_id: api.tenant, user_id: api.principal, revision: api.revision,
});
vi.mock("@/lib/useAuth", () => ({
  default: () => ({
    isAuthenticated: api.signedIn, isLoading: api.loading,
    user: api.signedIn ? { tenant_id: api.tenant, user_id: api.principal } : null,
  }),
}));
vi.mock("@/lib/api", () => ({
  apiClient: {
    get: (...args: unknown[]) => args[0] === "/api/automation/providers/capabilities" ? Promise.resolve(discoveryFixture) : api.get(...args),
    post: (...args: unknown[]) => api.post(...args),
    put: (...args: unknown[]) => api.put(...args),
    delete: (...args: unknown[]) => api.delete(...args),
  },
  captureApiPrincipalScope: (tenant: string, user: string) =>
    api.signedIn && tenant === api.tenant && user === api.principal ? currentScope() : null,
  isCurrentApiPrincipalScope: (scope: TestScope) => api.signedIn &&
    scope.tenant_id === api.tenant && scope.user_id === api.principal && scope.revision === api.revision,
}));

import JobsPage from "@/components/automation/JobsPage";
import { buildStudioProjection, StudioGraphCanvas } from "@/components/automation/StudioGraphCanvas";
import { JobWorkflowCanvas, type WorkflowTask } from "@/components/automation/JobWorkflowCanvas";
import { fetchAutomationProviders } from "@/components/automation/providerContracts";

beforeEach(() => {
  vi.resetAllMocks();
  api.tenant = "tenant-1";
  api.principal = "user-1";
  api.revision = 1;
  api.signedIn = true;
  api.loading = false;
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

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
    for (const action of ["Run job", "Schedule job", "Export template"]) {
      const button = screen.getByRole("button", { name: `${action} Morning Briefing` });
      expect(button.hasAttribute("disabled")).toBe(true);
    }
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => {
      expect(api.put).toHaveBeenCalledWith(
        "/api/automation/jobs/job-1",
        expect.objectContaining({
          name: "Updated Briefing",
          expected_revision: "rev-abc123",
        }), {}, currentScope()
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
    expect(canvas.className).toContain("min-h-[520px]");
    expect(canvas.className).toContain("flex-1");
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


describe("KAS-UX-03B principal-scoped editor lifecycle", () => {
  const job = (id: string, name: string, revision = "rev-1") => ({
    id, name, revision, description: "Saved description", status: "Pending",
    trigger: "Manual Run", tasks: [{ task_id: "t1", name: "Research" }],
  });
  const first = job("job-1", "Private briefing");
  const second = job("job-2", "Other workflow");
  const deferred = <T,>() => {
    let resolve!: (value: T) => void;
    let reject!: (reason: unknown) => void;
    const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
    return { promise, resolve, reject };
  };
  const catalog = (tenant: string) => ({
    selection: {
      tenant_id: tenant, task_provider_id: "tasks", workflow_provider_id: "jobs",
      scheduler_provider_id: "scheduler", editor_id: "studio", revision: 1,
    },
    providers: [
      { provider_id: "jobs", kind: "workflow_automation", display_name: "Native jobs",
        deployment: "builtin", first_party: true, enabled: true, status: "active",
        capabilities: { supports_edit: true, supports_read: true } },
    ],
  });

  beforeEach(() => {
    api.get.mockImplementation((path: string, scope?: TestScope) => {
      if (path === "/api/automation/providers") return Promise.resolve(catalog(scope?.tenant_id ?? api.tenant));
      if (path === "/api/tasks/") return Promise.resolve([{ id: "t1", name: "Research" }]);
      if (path === "/api/automation/stats/") return Promise.resolve({ conditionContractsQualified: true });
      if (path === "/api/automation/jobs/job-1") return Promise.resolve(job("job-1", "Latest briefing", "rev-2"));
      if (path === "/api/automation/jobs/") return Promise.resolve(
        scope?.user_id === "user-2" || scope?.tenant_id === "tenant-2"
          ? [job("job-1", "Different owner's workflow")] : [first, second],
      );
      return Promise.reject(new Error("Unexpected endpoint"));
    });
  });

  const openFirst = async () => {
    fireEvent.click(await screen.findByRole("button", { name: "Open Private briefing in Studio" }));
    expect(await screen.findByText("Revision rev-1")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Job name"), { target: { value: "Private draft" } });
  };

  it("preserves the new draft when inspecting saved jobs; switching dirty saved workflows requires consent", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    render(<JobsPage />);
    fireEvent.change(screen.getByLabelText("Job name"), { target: { value: "New draft" } });
    await openFirst();
    fireEvent.click(screen.getByRole("button", { name: "Open Other workflow in Studio" }));
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText("Job name")).toHaveValue("Private draft");
    fireEvent.click(screen.getByRole("button", { name: "New workflow draft" }));
    expect(screen.getByLabelText("Job name")).toHaveValue("Private draft");
    confirm.mockReturnValue(true);
    fireEvent.click(screen.getByRole("button", { name: "New workflow draft" }));
    expect(screen.getByLabelText("Job name")).toHaveValue("New draft");
    expect(api.put).not.toHaveBeenCalled();
  });

  it("blocks duplicate submissions, competing workflow selection and edits while saving; then uses the authoritative revision", async () => {
    const response = deferred<ReturnType<typeof job>>();
    api.put.mockReturnValueOnce(response.promise);
    render(<JobsPage />);
    await openFirst();
    const save = screen.getByRole("button", { name: "Save changes" });
    act(() => {
      save.click();
      save.click();
    });
    expect(api.put).toHaveBeenCalledTimes(1);
    expect(api.put).toHaveBeenCalledWith("/api/automation/jobs/job-1",
      expect.objectContaining({ name: "Private draft", expected_revision: "rev-1" }), {}, currentScope());
    const other = screen.getByRole("button", { name: "Open Other workflow in Studio" });
    expect(other).toBeDisabled();
    expect(screen.getByRole("button", { name: "New workflow draft" })).toBeDisabled();
    expect(screen.getByLabelText("Job name")).toBeDisabled();
    fireEvent.click(other);
    expect(screen.getByLabelText("Job name")).toHaveValue("Private draft");
    await act(async () => response.resolve(job("job-1", "Private draft", "rev-2")));
    expect(await screen.findByText("Revision rev-2")).toBeTruthy();
    expect(screen.queryByText("Unsaved changes")).toBeNull();
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    fireEvent.click(await screen.findByRole("button", { name: "Open Other workflow in Studio" }));
    expect(screen.getByLabelText("Job name")).toHaveValue("Other workflow");
  });

  it.each(["success", "failure"] as const)("ignores stale save %s after account change even when job IDs collide", async outcome => {
    const response = deferred<ReturnType<typeof job>>();
    api.put.mockReturnValueOnce(response.promise);
    const view = render(<JobsPage />);
    await openFirst();
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    api.principal = "user-2";
    api.revision += 1;
    view.rerender(<JobsPage />);
    expect(screen.queryByDisplayValue("Private draft")).toBeNull();
    expect(screen.queryByText("Private briefing")).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "Open Different owner's workflow in Studio" }));
    await screen.findByText("Revision rev-1");
    const readCount = api.get.mock.calls.length;
    await act(async () => {
      if (outcome === "success") response.resolve(job("job-1", "Old account response", "rev-99"));
      else response.reject(Object.assign(new Error("Old account conflict"), { status: 409 }));
    });
    expect(screen.getByLabelText("Job name")).toHaveValue("Different owner's workflow");
    expect(screen.queryByText("Revision rev-99")).toBeNull();
    expect(screen.queryByText("Revision conflict")).toBeNull();
    expect(api.get.mock.calls.length).toBe(readCount);
  });

  it("clears private drafts at sign-out and same-principal reauthentication", async () => {
    const view = render(<JobsPage />);
    await openFirst();
    api.signedIn = false;
    api.revision += 1;
    view.rerender(<JobsPage />);
    expect(screen.queryByDisplayValue("Private draft")).toBeNull();
    expect(screen.queryByText("Private briefing")).toBeNull();
    api.signedIn = true;
    api.revision += 1;
    view.rerender(<JobsPage />);
    await openFirst();
    api.revision += 1;
    view.rerender(<JobsPage />);
    expect(screen.queryByDisplayValue("Private draft")).toBeNull();
    expect(screen.queryByLabelText("Editable workflow studio")).toBeNull();
  });

  it("isolates identical user and workflow IDs across tenants", async () => {
    const view = render(<JobsPage />);
    await openFirst();
    // No auth revision change: tenant identity alone must invalidate the workspace.
    api.tenant = "tenant-2";
    view.rerender(<JobsPage />);
    expect(screen.queryByDisplayValue("Private draft")).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "Open Different owner's workflow in Studio" }));
    expect(await screen.findByText("Revision rev-1")).toBeTruthy();
    expect(screen.getByLabelText("Job name")).toHaveValue("Different owner's workflow");
    expect(api.get).toHaveBeenCalledWith("/api/automation/jobs/", currentScope());
  });

  it("refreshes a focused dirty editor without discarding it and blocks save on a changed revision", async () => {
    const originalGet = api.get.getMockImplementation()!;
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    let refresh = false;
    api.get.mockImplementation((path: string, scope: TestScope) =>
      path === "/api/automation/jobs/" && refresh
        ? Promise.resolve([job("job-1", "Changed elsewhere", "rev-2"), second])
        : originalGet(path, scope));
    render(<JobsPage />);
    await openFirst();
    fireEvent.click(screen.getByRole("button", { name: "Focus Studio" }));
    refresh = true;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await screen.findByText("Revision conflict");
    expect(screen.getByLabelText("Job name")).toHaveValue("Private draft");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(confirm).not.toHaveBeenCalled();
    expect(api.put).not.toHaveBeenCalled();
  });

  it.each(["unavailable", "missing"])("retains the open draft but blocks saving when refresh is %s", async (failure) => {
    const originalGet = api.get.getMockImplementation()!;
    let refresh = false;
    api.get.mockImplementation((path: string, scope: TestScope) =>
      path === "/api/automation/jobs/" && refresh
        ? failure === "missing" ? Promise.resolve([second]) : Promise.reject(new Error("offline"))
        : originalGet(path, scope));
    render(<JobsPage />);
    await openFirst();
    refresh = true;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await screen.findByText("Reload required");
    expect(screen.getByLabelText("Job name")).toHaveValue("Private draft");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(api.put).not.toHaveBeenCalled();
  });

  it("retains a dirty draft on a same-definition refresh and updates recorded results", async () => {
    const originalGet = api.get.getMockImplementation()!;
    let refresh = false;
    api.get.mockImplementation((path: string, scope: TestScope) =>
      path === "/api/automation/jobs/" && refresh
        ? Promise.resolve([{ ...first, last_results: [{ step: "Research", response: "New result", success: true }] }, second])
        : originalGet(path, scope));
    render(<JobsPage />);
    await openFirst();
    refresh = true;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    fireEvent.click(await screen.findByRole("button", { name: "Show execution" }));
    expect(within(screen.getByTestId("studio-execution-drawer")).getByText("New result")).toBeTruthy();
    expect(screen.getByLabelText("Job name")).toHaveValue("Private draft");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeEnabled();
  });

  it("locks a pending refresh and ignores its result after an identity transition", async () => {
    const originalGet = api.get.getMockImplementation()!;
    const response = deferred<ReturnType<typeof job>[]>();
    let refresh = false;
    api.get.mockImplementation((path: string, scope: TestScope) =>
      path === "/api/automation/jobs/" && refresh && scope.user_id === "user-1"
        ? response.promise : originalGet(path, scope));
    const view = render(<JobsPage />);
    await openFirst();
    refresh = true;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(screen.getByRole("button", { name: "Refresh" })).toBeDisabled();
    expect(screen.getByLabelText("Job name")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    api.principal = "user-2";
    view.rerender(<JobsPage />);
    await screen.findByRole("button", { name: "Open Different owner's workflow in Studio" });
    await act(async () => response.resolve([job("job-1", "Old account refresh", "rev-2")]));
    expect(screen.queryByText("Old account refresh")).toBeNull();
    expect(screen.queryByDisplayValue("Private draft")).toBeNull();
    expect(api.put).not.toHaveBeenCalled();
  });

  it("requires a verified provider edit capability instead of permitting fallback defaults", async () => {
    const originalGet = api.get.getMockImplementation()!;
    api.get.mockImplementation((path: string, scope: TestScope) =>
      path === "/api/automation/providers" ? Promise.reject(new Error("provider unavailable")) : originalGet(path, scope));
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Open Private briefing in Studio" }));
    expect(await screen.findByText(/Read-only workflow/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Save changes" })).toBeNull();
    expect(api.put).not.toHaveBeenCalled();
  });

  it("keeps the conflict draft on cancelled/failed reload, then reloads the same job with its latest revision", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    api.put.mockRejectedValueOnce(Object.assign(new Error("conflict"), { status: 409 }));
    const originalGet = api.get.getMockImplementation()!;
    let failReload = true;
    api.get.mockImplementation((path: string, scope: TestScope) =>
      path === "/api/automation/jobs/job-1" && failReload ? Promise.reject(new Error("offline")) : originalGet(path, scope));
    render(<JobsPage />);
    await openFirst();
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByText("Revision conflict");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Reload latest" }));
    expect(api.get).not.toHaveBeenCalledWith("/api/automation/jobs/job-1", currentScope());
    confirm.mockReturnValue(true);
    fireEvent.click(screen.getByRole("button", { name: "Reload latest" }));
    await screen.findByText(/Your draft was retained; try reloading again/);
    expect(screen.getByLabelText("Job name")).toHaveValue("Private draft");
    failReload = false;
    fireEvent.click(screen.getByRole("button", { name: "Reload latest" }));
    expect(await screen.findByText("Revision rev-2")).toBeTruthy();
    expect(screen.getByLabelText("Job name")).toHaveValue("Latest briefing");
    expect(screen.queryByText("Revision conflict")).toBeNull();
    expect(api.get).toHaveBeenCalledWith("/api/automation/jobs/job-1", currentScope());
    fireEvent.change(screen.getByLabelText("Job name"), { target: { value: "Retry" } });
    api.put.mockResolvedValueOnce(job("job-1", "Retry", "rev-3"));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Revision rev-3")).toBeTruthy();
    expect(api.put).toHaveBeenLastCalledWith("/api/automation/jobs/job-1",
      expect.objectContaining({ expected_revision: "rev-2" }), {}, currentScope());
  });

  it("rejects a mismatched save response without losing unsaved changes", async () => {
    api.put.mockResolvedValueOnce(second);
    render(<JobsPage />);
    await openFirst();
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByText(/save outcome could not be verified/);
    expect(screen.getByLabelText("Job name")).toHaveValue("Private draft");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(within(screen.getByLabelText("Editable workflow studio")).queryByText("Other workflow")).toBeNull();
  });

  it("does not render a stale provider catalog from another tenant", async () => {
    const originalGet = api.get.getMockImplementation()!;
    api.get.mockImplementation((path: string, scope: TestScope) =>
      path === "/api/automation/providers" ? Promise.resolve(catalog("other-tenant")) : originalGet(path, scope));
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Open Private briefing in Studio" }));
    expect(await screen.findByText(/Read-only workflow/)).toBeTruthy();
    expect(screen.queryByText("Workflows: Native jobs")).toBeNull();
    expect(screen.queryByRole("button", { name: "Save changes" })).toBeNull();
  });

  it("does not allow an old reload to repopulate the editor after signing out", async () => {
    const response = deferred<ReturnType<typeof job>>();
    const originalGet = api.get.getMockImplementation()!;
    api.get.mockImplementation((path: string, scope: TestScope) =>
      path === "/api/automation/jobs/job-1" ? response.promise : originalGet(path, scope));
    vi.spyOn(window, "confirm").mockReturnValue(true);
    api.put.mockRejectedValueOnce(Object.assign(new Error("conflict"), { status: 409 }));
    const view = render(<JobsPage />);
    await openFirst();
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByText("Revision conflict");
    fireEvent.click(screen.getByRole("button", { name: "Reload latest" }));
    expect(screen.getByRole("button", { name: "Reloading latest…" })).toBeDisabled();
    api.signedIn = false;
    api.revision += 1;
    view.rerender(<JobsPage />);
    const reads = api.get.mock.calls.length;
    await act(async () => response.resolve(job("job-1", "Old reloaded workflow", "rev-99")));
    expect(screen.queryByText("Old reloaded workflow")).toBeNull();
    expect(screen.queryByDisplayValue("Private draft")).toBeNull();
    expect(api.get.mock.calls.length).toBe(reads);
  });

  it("warns on leaving a dirty browser document but not an untouched editor", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Open Private briefing in Studio" }));
    await screen.findByText("Revision rev-1");
    const departure = () => new Event("beforeunload", { cancelable: true });
    const clean = departure();
    window.dispatchEvent(clean);
    expect(clean.defaultPrevented).toBe(false);
    fireEvent.change(screen.getByLabelText("Job name"), { target: { value: "Dirty" } });
    const dirty = departure();
    window.dispatchEvent(dirty);
    expect(dirty.defaultPrevented).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "New workflow draft" }));
    expect(confirm).toHaveBeenCalledTimes(1);
    const discarded = departure();
    window.dispatchEvent(discarded);
    expect(discarded.defaultPrevented).toBe(false);
  });

  it("requires explicitly discarding a selected dirty definition on deletion and locks the editor during the request", async () => {
    const response = deferred<void>();
    api.delete.mockReturnValueOnce(response.promise);
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    render(<JobsPage />);
    await openFirst();
    const remove = screen.getByRole("button", { name: "Delete job Private briefing" });
    fireEvent.click(remove);
    expect(confirm).toHaveBeenCalledWith("Delete this workflow and discard its unsaved changes?");
    expect(api.delete).not.toHaveBeenCalled();
    confirm.mockReturnValue(true);
    fireEvent.click(remove);
    expect(api.delete).toHaveBeenCalledWith("/api/automation/jobs/job-1", undefined, {}, currentScope());
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(screen.getByLabelText("Job name")).toBeDisabled();
    await act(async () => response.resolve());
    expect(screen.queryByDisplayValue("Private draft")).toBeNull();
    expect(screen.queryByLabelText("Editable workflow studio")).toBeNull();
  });

  it("refreshes a clean open workflow with a non-running snapshot and toggles library focus (KAS-UX-03B2)", async () => {
    let jobsFetchCount = 0;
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
      if (path === "/api/automation/jobs/") {
        jobsFetchCount += 1;
        return Promise.resolve([
          {
            id: "job-1",
            name: "Morning Briefing",
            description: "Daily",
            revision: jobsFetchCount === 1 ? "rev-running" : "rev-ready",
            status: jobsFetchCount === 1 ? "Running" : "Pending",
            tasks: [{ task_id: "t1", name: "Research" }],
            last_results: [{ step: "Research", success: true, accepted: true, response: "Briefing complete." }],
          },
        ]);
      }
      return Promise.resolve([]);
    });

    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Open Morning Briefing in Studio" }));
    expect(await screen.findByText(/Read-only while execution is active/)).toBeTruthy();

    // Toggle library focus off and back on
    fireEvent.click(screen.getByRole("button", { name: "Focus Studio" }));
    expect(screen.queryByText("Active Job Definitions")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Workflow Library (1)" }));
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(jobsFetchCount).toBeGreaterThanOrEqual(2));

    // Refresh updates the open editor without requiring another library selection.
    expect(await screen.findByText("Revision rev-ready")).toBeTruthy();

    // Execution drawer is collapsible inside Studio
    fireEvent.click(screen.getByRole("button", { name: "Show execution" }));
    const drawer = screen.getByTestId("studio-execution-drawer");
    expect(drawer).toBeTruthy();
    expect(within(drawer).getByText("Briefing complete.")).toBeTruthy();
  });

  it("refreshes Studio execution drawer when last_results changes on the same revision and preserves degraded fallback provenance", async () => {
    let jobsFetchCount = 0;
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
      if (path === "/api/automation/jobs/") {
        jobsFetchCount += 1;
        return Promise.resolve([
          {
            id: "job-1",
            name: "Morning Briefing",
            description: "Daily",
            revision: "rev-1",
            status: "Pending",
            tasks: [{ task_id: "t1", name: "Research" }],
            last_results:
              jobsFetchCount === 1
                ? [{ step: "Research", success: true, accepted: true, response: "Initial run." }]
                : [
                    {
                      step: "Research",
                      success: true,
                      accepted: true,
                      degraded: true,
                      degradation_reason: "Primary model timed out",
                      actual_provider: "ollama",
                      actual_model: "qwen2.5:1.5b",
                      response: "Fallback briefing complete.",
                    },
                  ],
          },
        ]);
      }
      return Promise.resolve([]);
    });

    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Open Morning Briefing in Studio" }));
    fireEvent.click(await screen.findByRole("button", { name: "Show execution" }));
    expect(within(screen.getByTestId("studio-execution-drawer")).getByText("Initial run.")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(jobsFetchCount).toBeGreaterThanOrEqual(2));

    // Refresh updates the open execution drawer without reopening the job.
    const drawer = screen.getByTestId("studio-execution-drawer");
    expect(await within(drawer).findByText("Fallback briefing complete.")).toBeTruthy();
    expect(within(drawer).getByText(/degraded fallback \(Primary model timed out\)/)).toBeTruthy();
    expect(within(drawer).getByText(/Provider · ollama · Model · qwen2\.5:1\.5b/)).toBeTruthy();
  });

});


describe("KAS-UX-04 canvas-first responsive workspace", () => {
  it("opens the real task palette from the graph, adds a saved task and preserves its inspector", () => {
    function Harness() {
      const [tasks, setTasks] = React.useState<WorkflowTask[]>([]);
      return <JobWorkflowCanvas tasks={tasks} library={[{ id: "research", name: "Research" }]}
        libraryState="ready" onChange={setTasks} onRetry={() => {}} />;
    }
    render(<Harness />);
    const compact = within(screen.getByLabelText("Compact workspace panels"));
    expect(compact.getByRole("button", { name: "Canvas" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByRole("button", { name: "Add first task" }));
    expect(compact.getByRole("button", { name: "Tasks" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByLabelText("Search task library")).toHaveFocus();
    fireEvent.click(screen.getByRole("button", { name: "Add Research" }));
    expect(compact.getByRole("button", { name: "Canvas" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Step 1: Research" })).toBeTruthy();
    fireEvent.click(compact.getByRole("button", { name: "Step 1" }));
    expect(compact.getByRole("button", { name: "Step 1" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.change(screen.getByLabelText("Step instructions"), { target: { value: "Verify sources" } });
    fireEvent.click(compact.getByRole("button", { name: "Canvas" }));
    fireEvent.click(compact.getByRole("button", { name: "Step 1" }));
    expect(screen.getByLabelText("Step instructions")).toHaveValue("Verify sources");
  });

  it("collapses desktop panels independently and reopens the inspector when a node is selected", () => {
    render(<JobWorkflowCanvas tasks={[{ id: "r", name: "Research" }]}
      library={[{ id: "r", name: "Research" }]} libraryState="ready" onChange={() => {}} onRetry={() => {}} />);
    const library = screen.getByRole("button", { name: "Toggle task library" });
    const inspector = screen.getByRole("button", { name: "Toggle step inspector" });
    fireEvent.click(library);
    fireEvent.click(inspector);
    expect(library).toHaveAttribute("aria-expanded", "false");
    expect(inspector).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(screen.getByRole("button", { name: "Step 1: Research" }));
    expect(inspector).toHaveAttribute("aria-expanded", "true");
    expect(library).toHaveAttribute("aria-expanded", "false");
  });

  it("never advertises editable node creation in read-only inspection", () => {
    render(<JobWorkflowCanvas tasks={[]} library={[]} libraryState="ready"
      readOnly onChange={() => {}} onRetry={() => {}} />);
    expect(screen.queryByRole("button", { name: "Add first task" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Toggle task library" })).toBeNull();
    expect(screen.getByText("No saved steps")).toBeTruthy();
  });
});
