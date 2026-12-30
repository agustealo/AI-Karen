import { discoveryFixture } from "./studioDiscoveryFixture";
import React from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), principal: "A", scoped: true }));
vi.mock("@/lib/useAuth", () => ({
  default: () => ({ isAuthenticated: true, isLoading: false, user: { tenant_id: "tenant", user_id: api.principal } }),
}));
vi.mock("@/lib/api", () => ({
  apiClient: { get: (...args: unknown[]) => args[0] === "/api/automation/providers/capabilities" ? Promise.resolve(discoveryFixture) : api.get(...args), post: (...args: unknown[]) => api.post(...args) },
  captureApiPrincipalScope: () => (api.scoped ? { tenant_id: "tenant", user_id: api.principal, revision: 1 } : null),
  isCurrentApiPrincipalScope: (scope: { user_id: string }) => api.scoped && scope.user_id === api.principal,
}));

import JobsPage from "@/components/automation/JobsPage";

const createObjectURL = vi.fn<(blob: Blob) => string>().mockReturnValue("blob:template");
const revokeObjectURL = vi.fn();

const TEMPLATE = {
  kind: "karen.job-template",
  apiVersion: 1,
  name: "Morning briefing",
  description: "Daily Jamaica briefing",
  trigger: "Manual Run",
  steps: [{ task: "Research", instructions: "Focus on Kingston" }],
  exported_at: "2026-12-23T00:00:00+00:00",
  source: { product: "AI-Karen" },
};

const V2_TEMPLATE = {
  ...TEMPLATE,
  apiVersion: 2,
  steps: [
    { task: "Research", instructions: "Focus on Kingston" },
    { task: "Write", inputs: [
      { name: "evidence", type: "string", source: { step: 0, field: "answer" }, required: true },
      { name: "citations", type: "array", source: { step: 0, field: "citations" }, required: false },
    ] },
  ],
};

const JOBS = [{ id: "job1", name: "Saved job", description: "Existing", tasks: [{ task_id: "research", name: "Research" }] }];

beforeAll(() => {
  Object.defineProperty(URL, "createObjectURL", { value: createObjectURL, configurable: true });
  Object.defineProperty(URL, "revokeObjectURL", { value: revokeObjectURL, configurable: true });
});

beforeEach(async () => {
  await import("@/lib/api");
  vi.clearAllMocks();
  api.principal = "A";
  api.scoped = true;
  api.get.mockImplementation((path: string) => Promise.resolve(
    path === "/api/tasks/"
      ? [{ id: "research", name: "Research" }, { id: "write", name: "Write" }]
      : path === "/api/automation/stats/"
        ? { conditionContractsQualified: true }
        : path === "/api/automation/jobs/job1/template"
          ? TEMPLATE
          : JOBS));
  api.post.mockResolvedValue({ id: "new", name: "Morning briefing", status: "Pending", tasks: [] });
});
afterEach(cleanup);

describe("Job template portability", () => {
  it("exports an owned job only after reviewing the exact template and acknowledging sensitive content", async () => {
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Export template Saved job" }));
    await waitFor(() => expect(api.get).toHaveBeenCalledWith("/api/automation/jobs/job1/template", expect.anything()));
    expect((await screen.findByLabelText("Template contents")).textContent).toBe(JSON.stringify(TEMPLATE, null, 2));
    expect(createObjectURL).not.toHaveBeenCalled();
    const download = screen.getByRole("button", { name: "Download reviewed template" }) as HTMLButtonElement;
    expect(download.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText("I reviewed the template for sensitive content"));
    fireEvent.click(download);
    await waitFor(() => expect(createObjectURL).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(revokeObjectURL).toHaveBeenCalledWith("blob:template"));
    const blob = createObjectURL.mock.calls[0][0];
    const downloaded = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.onerror = reject;
      reader.readAsText(blob);
    });
    expect(downloaded).toBe(JSON.stringify(TEMPLATE, null, 2));
  });

  it("previews and downloads a bound V2 template without changing its input declarations", async () => {
    const originalGet = api.get.getMockImplementation()!;
    api.get.mockImplementation((path: string, scope: unknown) =>
      path === "/api/automation/jobs/job1/template" ? Promise.resolve(V2_TEMPLATE) : originalGet(path, scope));
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Export template Saved job" }));
    expect((await screen.findByLabelText("Template contents")).textContent).toBe(JSON.stringify(V2_TEMPLATE, null, 2));
    expect(createObjectURL).not.toHaveBeenCalled();
    fireEvent.click(screen.getByLabelText("I reviewed the template for sensitive content"));
    fireEvent.click(screen.getByRole("button", { name: "Download reviewed template" }));
    const blob = createObjectURL.mock.calls[0][0];
    const downloaded = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.onerror = reject;
      reader.readAsText(blob);
    });
    expect(JSON.parse(downloaded)).toEqual(V2_TEMPLATE);
  });

  it("previews typed V2 bindings and submits the original document with local mapping", async () => {
    api.post.mockResolvedValueOnce({ id: "new", name: "Morning briefing", status: "Pending", tasks: [] });
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Import template" }));
    fireEvent.change(screen.getByLabelText("Template JSON"), { target: { value: JSON.stringify(V2_TEMPLATE) } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect template" }));
    expect(await screen.findByText("evidence (string, required) · from step 1: answer")).toBeTruthy();
    expect(screen.getByText("citations (array, optional) · from step 1: citations")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Create job from template" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/automation/jobs/import-template",
      { template: V2_TEMPLATE, task_map: { Research: "research", Write: "write" } },
      {}, { tenant_id: "tenant", user_id: "A", revision: 1 }));
  });

  it("reuses local mapped source contract checks before importing structured bindings", async () => {
    const originalGet = api.get.getMockImplementation()!;
    api.get.mockImplementation((path: string, scope: unknown) => path === "/api/tasks/"
      ? Promise.resolve([
        { id: "research", name: "Research" }, { id: "write", name: "Write" },
        { id: "qualified", name: "Qualified research", verificationContract: {
          schema: { type: "object", properties: { ready: { type: "boolean" } } },
        } },
      ]) : originalGet(path, scope));
    const template = { ...V2_TEMPLATE, steps: [V2_TEMPLATE.steps[0], {
      task: "Write", inputs: [
        { name: "ready", type: "boolean", source: { step: 0, field: "structured", path: "ready" } },
      ],
    }] };
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Import template" }));
    fireEvent.change(screen.getByLabelText("Template JSON"), { target: { value: JSON.stringify(template) } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect template" }));
    expect(await screen.findByText("ready (boolean, required) · from step 1: structured.ready")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("path is not declared by the source task contract");
    const create = screen.getByRole("button", { name: "Create job from template" }) as HTMLButtonElement;
    expect(create.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Research"), { target: { value: "qualified" } });
    expect(create.disabled).toBe(false);
    fireEvent.click(create);
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/automation/jobs/import-template",
      { template, task_map: { Research: "qualified", Write: "write" } }, {}, expect.anything()));
  });

  it.each([1, 3])("rejects unsupported binding template version %i before submission", async (apiVersion) => {
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Import template" }));
    fireEvent.change(screen.getByLabelText("Template JSON"), { target: { value: JSON.stringify({ ...V2_TEMPLATE, apiVersion }) } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect template" }));
    expect(screen.getByRole("alert").textContent).toContain(apiVersion === 1 ? "V1 cannot declare input bindings" : "Unsupported template version: 3");
    expect((screen.getByRole("button", { name: "Create job from template" }) as HTMLButtonElement).disabled).toBe(true);
    expect(api.post).not.toHaveBeenCalled();
  });

  it("does not download a dismissed or previous-principal export preview", async () => {
    const view = render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Export template Saved job" }));
    await screen.findByLabelText("Template contents");
    fireEvent.click(screen.getByRole("button", { name: "Cancel export" }));
    expect(createObjectURL).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Export template Saved job" }));
    await screen.findByLabelText("Template contents");
    api.principal = "B";
    view.rerender(<JobsPage />);
    expect(screen.queryByLabelText("Template contents")).toBeNull();
    expect(createObjectURL).not.toHaveBeenCalled();
  });

  it("invalidates inspection and mapping when template text changes", async () => {
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Import template" }));
    const raw = screen.getByLabelText("Template JSON");
    fireEvent.change(raw, { target: { value: JSON.stringify(TEMPLATE) } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect template" }));
    await screen.findByLabelText("Research");
    fireEvent.change(raw, { target: { value: JSON.stringify({ ...TEMPLATE, name: "New document" }) } });
    expect(screen.queryByLabelText("Research")).toBeNull();
    const create = screen.getByRole("button", { name: "Create job from template" }) as HTMLButtonElement;
    expect(create.disabled).toBe(true);
    fireEvent.click(create);
    expect(api.post).not.toHaveBeenCalled();
  });

  it("invalidates old inspection when choosing a file and ignores a file read after newer input", async () => {
    const read = vi.spyOn(FileReader.prototype, "readAsText").mockImplementation(() => {});
    try {
      render(<JobsPage />);
      fireEvent.click(await screen.findByRole("button", { name: "Import template" }));
      const raw = screen.getByLabelText("Template JSON") as HTMLTextAreaElement;
      fireEvent.change(raw, { target: { value: JSON.stringify(TEMPLATE) } });
      fireEvent.click(screen.getByRole("button", { name: "Inspect template" }));
      await screen.findByLabelText("Research");
      fireEvent.change(screen.getByLabelText("Choose template file"), {
        target: { files: [new File(["{}"], "template.json", { type: "application/json" })] },
      });
      expect(screen.queryByLabelText("Research")).toBeNull();
      expect(raw.value).toBe("");
      const newer = JSON.stringify({ ...TEMPLATE, name: "Newer manual text" });
      fireEvent.change(raw, { target: { value: newer } });
      const fileReader = read.mock.contexts[0] as FileReader;
      expect(fileReader).toBeDefined();
      Object.defineProperty(fileReader, "result", { value: JSON.stringify(TEMPLATE) });
      await act(async () => {
        fileReader.dispatchEvent(new ProgressEvent("load"));
      });
      expect(raw.value).toBe(newer);
      expect((screen.getByRole("button", { name: "Create job from template" }) as HTMLButtonElement).disabled).toBe(true);
    } finally {
      read.mockRestore();
    }
  });

  it("requires an explicit mapping when multiple eligible tasks share a name", async () => {
    const originalGet = api.get.getMockImplementation()!;
    api.get.mockImplementation((path: string, scope: unknown) =>
      path === "/api/tasks/" ? Promise.resolve([{ id: "one", name: "Research" }, { id: "two", name: "Research" }]) : originalGet(path, scope));
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Import template" }));
    fireEvent.change(screen.getByLabelText("Template JSON"), { target: { value: JSON.stringify(TEMPLATE) } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect template" }));
    const select = await screen.findByLabelText("Research") as HTMLSelectElement;
    expect(select.value).toBe("");
    expect(screen.getByRole("option", { name: "Research (one)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "Research (two)" })).toBeTruthy();
    expect((screen.getByRole("button", { name: "Create job from template" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(select, { target: { value: "two" } });
    fireEvent.click(screen.getByRole("button", { name: "Create job from template" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/automation/jobs/import-template",
      expect.objectContaining({ task_map: { Research: "two" } }), {}, expect.anything()));
  });

  it("does not substitute an unattended task for a same-name review-required task", async () => {
    const originalGet = api.get.getMockImplementation()!;
    api.get.mockImplementation((path: string, scope: unknown) =>
      path === "/api/tasks/" ? Promise.resolve([
        { id: "one", name: "Research" },
        { id: "review", name: "Research", acceptanceCriteria: "Human approval" },
      ]) : originalGet(path, scope));
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Import template" }));
    fireEvent.change(screen.getByLabelText("Template JSON"), { target: { value: JSON.stringify(TEMPLATE) } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect template" }));
    expect((await screen.findByLabelText("Research") as HTMLSelectElement).value).toBe("");
    expect((screen.getByRole("option", { name: "Research (review) (human review required)" }) as HTMLOptionElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Create job from template" }) as HTMLButtonElement).disabled).toBe(true);
    expect(api.post).not.toHaveBeenCalled();
  });

  it("treats a prototype-shaped task name as an ordinary unmapped reference", async () => {
    const template = { ...TEMPLATE, steps: [{ task: "__proto__" }] };
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Import template" }));
    fireEvent.change(screen.getByLabelText("Template JSON"), { target: { value: JSON.stringify(template) } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect template" }));
    const select = await screen.findByLabelText("__proto__") as HTMLSelectElement;
    expect(select.value).toBe("");
    expect((screen.getByRole("button", { name: "Create job from template" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(select, { target: { value: "research" } });
    fireEvent.click(screen.getByRole("button", { name: "Create job from template" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/automation/jobs/import-template",
      expect.objectContaining({ task_map: Object.fromEntries([["__proto__", "research"]]) }), {}, expect.anything()));
  });

  it("refuses to download a template that fails client verification", async () => {
    api.get.mockImplementation((path: string) => Promise.resolve(
      path === "/api/automation/jobs/job1/template" ? { kind: "something-else" } :
        path === "/api/tasks/" ? [{ id: "research", name: "Research" }] :
        path === "/api/automation/stats/" ? { conditionContractsQualified: true } : JOBS));
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Export template Saved job" }));
    await waitFor(() => expect(screen.getByRole("status").textContent)
      .toContain("The template for Saved job could not be verified. Nothing was downloaded."));
    expect(createObjectURL).not.toHaveBeenCalled();
  });

  it("imports a pasted template through the import endpoint", async () => {
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Import template" }));
    fireEvent.change(screen.getByLabelText("Template JSON"), { target: { value: JSON.stringify(TEMPLATE) } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect template" }));
    expect((await screen.findByLabelText("Research") as HTMLSelectElement).value).toBe("research");
    fireEvent.click(screen.getByRole("button", { name: "Create job from template" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/automation/jobs/import-template", {
      template: TEMPLATE,
      task_map: { Research: "research" },
    }, {}, { tenant_id: "tenant", user_id: "A", revision: 1 }));
    await waitFor(() => expect(screen.queryByLabelText("Template JSON")).toBeNull());
    await waitFor(() => expect(screen.getByRole("status").textContent)
      .toContain("Imported job Morning briefing as a new manual definition. It is not scheduled and has not run."));
    await waitFor(() => {
      const refreshes = api.get.mock.calls.filter(call => call[0] === "/api/automation/jobs/");
      expect(refreshes.length).toBeGreaterThanOrEqual(2);
    });
  });

  it("blocks creation until every template reference is mapped", async () => {
    const template = { ...TEMPLATE, steps: [{ task: "Research" }, { task: "Unknown task" }] };
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Import template" }));
    fireEvent.change(screen.getByLabelText("Template JSON"), { target: { value: JSON.stringify(template) } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect template" }));
    const unknown = await screen.findByLabelText("Unknown task") as HTMLSelectElement;
    expect(unknown.value).toBe("");
    expect(screen.getByRole("alert").textContent).toContain("Map every template task before creating: Unknown task");
    expect((screen.getByRole("button", { name: "Create job from template" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(unknown, { target: { value: "write" } });
    expect((screen.getByRole("button", { name: "Create job from template" }) as HTMLButtonElement).disabled).toBe(false);
    expect(api.post).not.toHaveBeenCalled();
  });

  it("reports invalid template JSON without submitting", async () => {
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Import template" }));
    fireEvent.change(screen.getByLabelText("Template JSON"), { target: { value: "not json" } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect template" }));
    expect((await screen.findByRole("alert")).textContent).toContain("The text is not valid JSON.");
    expect((screen.getByRole("button", { name: "Create job from template" }) as HTMLButtonElement).disabled).toBe(true);
    expect(api.post).not.toHaveBeenCalled();
  });

  it("keeps the dialog open with a typed message when the backend rejects an import", async () => {
    render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Import template" }));
    fireEvent.change(screen.getByLabelText("Template JSON"), { target: { value: JSON.stringify(TEMPLATE) } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect template" }));
    api.post.mockRejectedValueOnce({
      status: 400,
      message: "rejected",
      details: { detail: { code: "job_template_task_unresolved", message: "Template step 1 primary task" } },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create job from template" }));
    await waitFor(() => expect(screen.getByText("A template task has no mapping. Complete the mapping and try again.")).toBeTruthy());
    expect(screen.getByLabelText("Template JSON")).toBeTruthy();
  });

  it("does not surface a previous principal's late import result", async () => {
    let resolve!: (value: unknown) => void;
    api.post.mockReturnValueOnce(new Promise(yes => { resolve = yes; }));
    const view = render(<JobsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Import template" }));
    fireEvent.change(screen.getByLabelText("Template JSON"), { target: { value: JSON.stringify(TEMPLATE) } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect template" }));
    fireEvent.click(await screen.findByRole("button", { name: "Create job from template" }));
    expect(api.post).toHaveBeenCalledWith("/api/automation/jobs/import-template", expect.anything(),
      {}, { tenant_id: "tenant", user_id: "A", revision: 1 });
    api.principal = "B";
    view.rerender(<JobsPage />);
    expect(screen.queryByLabelText("Template JSON")).toBeNull();
    await screen.findByRole("button", { name: "Import template" });
    const readCount = api.get.mock.calls.length;
    await act(async () => resolve({ id: "old", name: "Private imported job", status: "Pending", tasks: [] }));
    expect(screen.queryByText(/Private imported job/)).toBeNull();
    expect(api.get.mock.calls.length).toBe(readCount);
  });

});
