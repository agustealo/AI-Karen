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
import { StudioGraphCanvas } from "@/components/automation/StudioGraphCanvas";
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
