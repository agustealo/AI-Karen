import React from "react";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { JobWorkflowCanvas, workflowIssues, structuredContractPaths, isElementPath, type WorkflowTask, type LibraryTask } from "@/components/automation/JobWorkflowCanvas";

const library = [
  { id: "search", name: "Research news", instructions: "Find sources", primaryAgent: "Researcher" },
  { id: "brief", name: "Write briefing", instructions: "Summarize sources" },
  { id: "review", name: "Approve briefing", acceptanceCriteria: "Human approval" },
];

function Editor() {
  const [tasks, setTasks] = React.useState<WorkflowTask[]>([]);
  return <>
    <JobWorkflowCanvas tasks={tasks} library={library} libraryState="ready" onChange={setTasks} onRetry={() => {}} />
    <output data-testid="payload">{JSON.stringify(tasks)}</output>
  </>;
}

afterEach(cleanup);

describe("Job workflow canvas", () => {
  it("adds, selects, edits, reorders and removes real task references", () => {
    render(<Editor />);
    fireEvent.click(screen.getByRole("button", { name: "Add Research news" }));
    fireEvent.click(screen.getByRole("button", { name: "Add Write briefing" }));
    expect(screen.getByRole("button", { name: "Step 2: Write briefing" }).getAttribute("aria-pressed")).toBe("true");
    fireEvent.change(screen.getByLabelText("Step instructions"), { target: { value: "Use Jamaican sources" } });
    const inspector = within(screen.getByLabelText("Step inspector"));
    fireEvent.click(inspector.getByRole("button", { name: "Earlier" }));
    let tasks = JSON.parse(screen.getByTestId("payload").textContent || "[]");
    expect(tasks.map((task: WorkflowTask) => task.id)).toEqual(["brief", "search"]);
    expect(tasks[0].instructions).toBe("Use Jamaican sources");
    fireEvent.click(inspector.getByRole("button", { name: "Remove" }));
    tasks = JSON.parse(screen.getByTestId("payload").textContent || "[]");
    expect(tasks.map((task: WorkflowTask) => task.id)).toEqual(["search"]);
  });

  it("duplicates independently and filters the task library", () => {
    render(<Editor />);
    fireEvent.change(screen.getByLabelText("Search task library"), { target: { value: "Researcher" } });
    expect(screen.queryByRole("button", { name: "Add Write briefing" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Add Research news" }));
    fireEvent.click(screen.getByRole("button", { name: "Duplicate" }));
    fireEvent.change(screen.getByLabelText("Step instructions"), { target: { value: "Second only" } });
    const tasks = JSON.parse(screen.getByTestId("payload").textContent || "[]");
    expect(tasks).toHaveLength(2);
    expect(screen.getByText("Find sources")).toBeTruthy();
    expect(tasks.map((task: WorkflowTask) => task.instructions)).toEqual([undefined, "Second only"]);
  });

  it("does not expose review-required tasks for unattended execution", () => {
    render(<Editor />);
    expect(screen.getByText(/Human review required/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Add Approve briefing" })).toBeNull();
  });

  it("shows unavailable state and retries without inventing tasks", () => {
    const retry = vi.fn();
    render(<JobWorkflowCanvas tasks={[]} library={[]} libraryState="unavailable" onChange={vi.fn()} onRetry={retry} />);
    expect(screen.getByRole("status").textContent).toContain("unavailable");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(retry).toHaveBeenCalledOnce();
  });
});

it("configures a verified boolean branch and preserves references across reordering", () => {
  const tasks = [
    { id: "check", name: "Check", verificationContract: { schema: { required: ["ready"], properties: { ready: { type: "boolean" } } } } },
    { id: "publish", name: "Publish" },
  ];
  function BranchEditor() {
    const [steps, setSteps] = React.useState<WorkflowTask[]>([]);
    return <><JobWorkflowCanvas tasks={steps} library={tasks} libraryState="ready" conditionsEnabled onChange={setSteps} onRetry={() => {}} />
      <output data-testid="steps">{JSON.stringify(steps)}</output></>;
  }
  render(<BranchEditor />);
  fireEvent.click(screen.getByRole("button", { name: "Add Check" }));
  fireEvent.click(screen.getByRole("button", { name: "Add Publish" }));
  fireEvent.change(screen.getByLabelText("Run condition"), { target: { value: "0" } });
  expect(JSON.parse(screen.getByTestId("steps").textContent || "[]")[1].when).toEqual({ source_step: 0, field: "ready", equals: true });
  fireEvent.change(screen.getByLabelText("Equals"), { target: { value: "false" } });
  fireEvent.click(screen.getByRole("button", { name: "Earlier" }));
  expect(JSON.parse(screen.getByTestId("steps").textContent || "[]")[1].when.equals).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Step 1: Check" }));
  expect((screen.getByRole("button", { name: "Remove" }) as HTMLButtonElement).disabled).toBe(true);
});

it("keeps a typed step override when a run condition is added or removed", () => {
  const tasks = [
    { id: "check", name: "Check", verificationContract: { schema: { required: ["ready"], properties: { ready: { type: "boolean" } } } } },
    { id: "publish", name: "Publish" },
  ];
  function BranchEditor() {
    const [steps, setSteps] = React.useState<WorkflowTask[]>([]);
    return <><JobWorkflowCanvas tasks={steps} library={tasks} libraryState="ready" conditionsEnabled onChange={setSteps} onRetry={() => {}} />
      <output data-testid="steps">{JSON.stringify(steps)}</output></>;
  }
  render(<BranchEditor />);
  fireEvent.click(screen.getByRole("button", { name: "Add Check" }));
  fireEvent.click(screen.getByRole("button", { name: "Add Publish" }));
  fireEvent.change(screen.getByLabelText("Step instructions"), { target: { value: "Keep this" } });
  fireEvent.change(screen.getByLabelText("Run condition"), { target: { value: "0" } });
  let steps = JSON.parse(screen.getByTestId("steps").textContent || "[]");
  expect(steps[1].instructions).toBe("Keep this");
  expect(steps[1].when).toEqual({ source_step: 0, field: "ready", equals: true });
  fireEvent.change(screen.getByLabelText("Run condition"), { target: { value: "" } });
  steps = JSON.parse(screen.getByTestId("steps").textContent || "[]");
  expect(steps[1].instructions).toBe("Keep this");
  expect(steps[1].when).toBeNull();
});

it("hides conditional editing until the runtime is qualified", () => {
  const tasks = [
    { id: "check", name: "Check", verificationContract: { schema: { required: ["ready"], properties: { ready: { type: "boolean" } } } } },
    { id: "publish", name: "Publish" },
  ];
  function Editor() {
    const [steps, setSteps] = React.useState<WorkflowTask[]>([]);
    return <JobWorkflowCanvas tasks={steps} library={tasks} libraryState="ready" onChange={setSteps} onRetry={() => {}} />;
  }
  render(<Editor />);
  fireEvent.click(screen.getByRole("button", { name: "Add Check" }));
  fireEvent.click(screen.getByRole("button", { name: "Add Publish" }));
  expect(screen.queryByLabelText("Run condition")).toBeNull();
  expect(screen.getByText(/until the task runtime produces verified structured output/)).toBeTruthy();
});

describe("typed step inputs (KAS-02D)", () => {
  it("binds a typed output from an earlier step and shows it on the step", () => {
    render(<Editor />);
    fireEvent.click(screen.getByRole("button", { name: "Add Research news" }));
    fireEvent.click(screen.getByRole("button", { name: "Add Write briefing" }));
    const inspector = within(screen.getByLabelText("Step inspector"));
    fireEvent.click(inspector.getByRole("button", { name: "Add input" }));
    fireEvent.change(inspector.getByLabelText("Bind from step"), { target: { value: "0" } });
    fireEvent.change(inspector.getByLabelText("Step output"), { target: { value: "answer" } });
    expect(inspector.getByText("Value type · string")).toBeTruthy();
    fireEvent.change(inspector.getByLabelText("Input name"), { target: { value: "topic" } });
    fireEvent.click(inspector.getByRole("button", { name: "Save input" }));
    const tasks = JSON.parse(screen.getByTestId("payload").textContent || "[]");
    expect(tasks[1].inputs).toEqual([{
      name: "topic", type: "string", required: true, source: { step: 0, field: "answer" },
    }]);
    expect(screen.getByText("Uses 1 input · topic")).toBeTruthy();
    expect(screen.getByText("← Step 1 · Answer")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Remove input topic" }));
    expect(JSON.parse(screen.getByTestId("payload").textContent || "[]")[1].inputs).toEqual([]);
  });

  it("binds contract-declared structured fields with normalized types", () => {
    const library = [{
      id: "research", name: "Research news", primaryAgent: "Researcher",
      verificationContract: { schema: {
        required: ["report"],
        properties: {
          report: { type: "object", properties: {
            summary: { type: "string" },
            count: { type: "integer" },
            evidence: { type: "array", items: { type: "string" } },
          } },
        },
      } },
    }];
    function StructuredEditor() {
      const [steps, setSteps] = React.useState<WorkflowTask[]>([]);
      return <><JobWorkflowCanvas tasks={steps} library={library} libraryState="ready" onChange={setSteps} onRetry={() => {}} />
        <output data-testid="payload">{JSON.stringify(steps)}</output></>;
    }
    render(<StructuredEditor />);
    fireEvent.click(screen.getByRole("button", { name: "Add Research news" }));
    fireEvent.click(screen.getByRole("button", { name: "Add Research news" }));
    const inspector = within(screen.getByLabelText("Step inspector"));
    fireEvent.click(inspector.getByRole("button", { name: "Add input" }));
    fireEvent.change(inspector.getByLabelText("Bind from step"), { target: { value: "0" } });
    const output = inspector.getByLabelText("Step output");
    fireEvent.change(output, { target: { value: "structured:report.summary" } });
    expect(inspector.getByText("Value type · string")).toBeTruthy();
    expect(inspector.getByText(/Declared types describe the contract, not that a value exists/)).toBeTruthy();
    fireEvent.change(inspector.getByLabelText("Input name"), { target: { value: "summary" } });
    fireEvent.click(inspector.getByRole("button", { name: "Save input" }));
    let tasks = JSON.parse(screen.getByTestId("payload").textContent || "[]");
    expect(tasks[1].inputs[0].source).toEqual({ step: 0, field: "structured", path: "report.summary" });
    expect(inspector.getByText("← Step 1 · structured · report.summary")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Remove input summary" }));
    fireEvent.click(inspector.getByRole("button", { name: "Add input" }));
    fireEvent.change(inspector.getByLabelText("Bind from step"), { target: { value: "0" } });
    fireEvent.change(inspector.getByLabelText("Step output"), { target: { value: "structured:report.count" } });
    expect(inspector.getByText("Value type · number")).toBeTruthy();
    fireEvent.change(inspector.getByLabelText("Input name"), { target: { value: "count" } });
    fireEvent.click(inspector.getByRole("button", { name: "Save input" }));
    tasks = JSON.parse(screen.getByTestId("payload").textContent || "[]");
    expect(tasks[1].inputs[0].type).toBe("number");
    fireEvent.click(screen.getByRole("button", { name: "Remove input count" }));
    fireEvent.click(inspector.getByRole("button", { name: "Add input" }));
    fireEvent.change(inspector.getByLabelText("Bind from step"), { target: { value: "0" } });
    fireEvent.change(inspector.getByLabelText("Step output"), { target: { value: "structured:report.evidence.0" } });
    expect(inspector.getByText(/a list-element path binds only when the list has an item/)).toBeTruthy();
    fireEvent.change(inspector.getByLabelText("Input name"), { target: { value: "first_item" } });
    fireEvent.click(inspector.getByRole("button", { name: "Save input" }));
    tasks = JSON.parse(screen.getByTestId("payload").textContent || "[]");
    expect(tasks[1].inputs[0]).toEqual({
      name: "first_item", type: "string", required: true,
      source: { step: 0, field: "structured", path: "report.evidence.0" },
    });
  });

  it("bounds structured path enumeration to the declared depth and count", () => {
    const deep: LibraryTask = { id: "deep", name: "Deep", verificationContract: { schema: { properties: {
      level1: { type: "object", properties: {
        level2: { type: "object", properties: {
          level3: { type: "array", items: { type: "string" } },
        } },
      } },
      rows: { type: "array", items: { type: "object", properties: {
        name: { type: "string" },
        tags: { type: "array", items: { type: "string" } },
      } } },
    } } } };
    const paths = structuredContractPaths(deep);
    expect(paths.every(item => item.path.split(".").length <= 3)).toBe(true);
    expect(paths.some(item => item.path === "level1.level2.level3")).toBe(true);
    expect(paths.some(item => item.path === "level1.level2.level3.0")).toBe(false);
    expect(paths.some(item => item.path === "rows.0.name")).toBe(true);
    expect(paths.some(item => item.path === "rows.0.tags")).toBe(true);
    expect(paths.some(item => item.path === "rows.0.tags.0")).toBe(false);
    expect(isElementPath("rows.0")).toBe(true);
    expect(isElementPath("rows")).toBe(false);
    const many: LibraryTask = { id: "many", name: "Many", verificationContract: { schema: { properties: {
      ...Object.fromEntries(Array.from({ length: 31 }, (_, index): [string, { type: string }] => [`field_${index}`, { type: "string" }])),
      complex: { type: "object", properties: { items: { type: "array", items: { type: "string" } } } },
    } } } };
    const bounded = structuredContractPaths(many);
    expect(bounded.length).toBe(32);
    expect(bounded.every(item => item.path.split(".").length <= 3)).toBe(true);
    const element: LibraryTask = { id: "element", name: "Element", verificationContract: { schema: { properties: {
      evidence: { type: "array", items: { type: "string" } },
    } } } };
    expect(structuredContractPaths(element).map(item => `${item.path} (${item.type})`))
      .toEqual(["evidence (array)", "evidence.0 (string)"]);
  });

  it("offers optional bindings and blocks saving an unnamed duplicate", () => {
    render(<Editor />);
    fireEvent.click(screen.getByRole("button", { name: "Add Research news" }));
    fireEvent.click(screen.getByRole("button", { name: "Add Write briefing" }));
    const inspector = within(screen.getByLabelText("Step inspector"));
    fireEvent.click(inspector.getByRole("button", { name: "Add input" }));
    fireEvent.change(inspector.getByLabelText("Bind from step"), { target: { value: "0" } });
    fireEvent.change(inspector.getByLabelText("Step output"), { target: { value: "citations" } });
    fireEvent.change(inspector.getByLabelText("Input name"), { target: { value: "refs" } });
    fireEvent.click(inspector.getByLabelText("Required — stop the job if this value is missing"));
    fireEvent.click(inspector.getByRole("button", { name: "Save input" }));
    const tasks = JSON.parse(screen.getByTestId("payload").textContent || "[]");
    expect(tasks[1].inputs[0]).toEqual({
      name: "refs", type: "array", required: false, source: { step: 0, field: "citations" },
    });
    fireEvent.click(inspector.getByRole("button", { name: "Add input" }));
    fireEvent.change(inspector.getByLabelText("Bind from step"), { target: { value: "0" } });
    fireEvent.change(inspector.getByLabelText("Step output"), { target: { value: "citations" } });
    fireEvent.change(inspector.getByLabelText("Input name"), { target: { value: "refs" } });
    const save = inspector.getByRole("button", { name: "Save input" }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    expect(inspector.getByText("This name is taken or invalid.")).toBeTruthy();
  });

  it("never offers conditional or later steps as binding sources", () => {
    const library = [
      { id: "check", name: "Check", verificationContract: { schema: { required: ["ready"], properties: { ready: { type: "boolean" } } } } },
      { id: "middle", name: "Middle" },
      { id: "write", name: "Write" },
    ];
    function BranchEditor() {
      const [steps, setSteps] = React.useState<WorkflowTask[]>([]);
      return <><JobWorkflowCanvas tasks={steps} library={library} libraryState="ready" conditionsEnabled onChange={setSteps} onRetry={() => {}} />
        <output data-testid="payload">{JSON.stringify(steps)}</output></>;
    }
    render(<BranchEditor />);
    fireEvent.click(screen.getByRole("button", { name: "Add Check" }));
    fireEvent.click(screen.getByRole("button", { name: "Add Middle" }));
    fireEvent.click(screen.getByRole("button", { name: "Add Write" }));
    fireEvent.click(screen.getByRole("button", { name: "Step 2: Middle" }));
    fireEvent.change(screen.getByLabelText("Run condition"), { target: { value: "0" } });
    fireEvent.click(screen.getByRole("button", { name: "Step 3: Write" }));
    const inspector = within(screen.getByLabelText("Step inspector"));
    fireEvent.click(inspector.getByRole("button", { name: "Add input" }));
    const sourceSelect = inspector.getByLabelText("Bind from step") as HTMLSelectElement;
    const options = Array.from(sourceSelect.options).map(option => option.text);
    expect(options).toEqual(["Choose an earlier step", "Step 1: Check"]);
    fireEvent.change(sourceSelect, { target: { value: "0" } });
    fireEvent.change(inspector.getByLabelText("Step output"), { target: { value: "answer" } });
    fireEvent.change(inspector.getByLabelText("Input name"), { target: { value: "topic" } });
    fireEvent.click(inspector.getByRole("button", { name: "Save input" }));
    const tasks = JSON.parse(screen.getByTestId("payload").textContent || "[]");
    expect(tasks[2].inputs[0].source).toEqual({ step: 0, field: "answer" });
  });

  it("keeps bindings attached across reordering and blocks invalid dependency moves", () => {
    render(<Editor />);
    fireEvent.click(screen.getByRole("button", { name: "Add Research news" }));
    fireEvent.click(screen.getByRole("button", { name: "Add Write briefing" }));
    fireEvent.click(screen.getByRole("button", { name: "Add Write briefing" }));
    fireEvent.click(screen.getByRole("button", { name: "Step 3: Write briefing" }));
    const inspector = within(screen.getByLabelText("Step inspector"));
    fireEvent.click(inspector.getByRole("button", { name: "Add input" }));
    fireEvent.change(inspector.getByLabelText("Bind from step"), { target: { value: "0" } });
    fireEvent.change(inspector.getByLabelText("Step output"), { target: { value: "sources" } });
    fireEvent.change(inspector.getByLabelText("Input name"), { target: { value: "sources_in" } });
    fireEvent.click(inspector.getByRole("button", { name: "Save input" }));
    // Reorder the source later: the binding must follow it.
    fireEvent.click(screen.getByRole("button", { name: "Step 1: Research news" }));
    fireEvent.click(inspector.getByRole("button", { name: "Later" }));
    const tasks = JSON.parse(screen.getByTestId("payload").textContent || "[]");
    expect(tasks.map((task: WorkflowTask) => task.id)).toEqual(["brief", "search", "brief"]);
    expect(tasks[2].inputs[0].source.step).toBe(1);
    // The moved source step is still referenced: removal is blocked.
    fireEvent.click(screen.getByRole("button", { name: "Step 2: Research news" }));
    expect((screen.getByRole("button", { name: "Remove" }) as HTMLButtonElement).disabled).toBe(true);
    // Moving the source past its consumer would orphan the binding: refused.
    fireEvent.click(inspector.getByRole("button", { name: "Later" }));
    expect(JSON.parse(screen.getByTestId("payload").textContent || "[]").map((task: WorkflowTask) => task.id)).toEqual(["brief", "search", "brief"]);
  });

  it("duplicates a step without detaching or mispointing bindings", () => {
    render(<Editor />);
    fireEvent.click(screen.getByRole("button", { name: "Add Research news" }));
    fireEvent.click(screen.getByRole("button", { name: "Add Write briefing" }));
    fireEvent.click(screen.getByRole("button", { name: "Add Write briefing" }));
    fireEvent.click(screen.getByRole("button", { name: "Step 3: Write briefing" }));
    const inspector = within(screen.getByLabelText("Step inspector"));
    fireEvent.click(inspector.getByRole("button", { name: "Add input" }));
    fireEvent.change(inspector.getByLabelText("Bind from step"), { target: { value: "1" } });
    fireEvent.change(inspector.getByLabelText("Step output"), { target: { value: "answer" } });
    fireEvent.change(inspector.getByLabelText("Input name"), { target: { value: "topic" } });
    fireEvent.click(inspector.getByRole("button", { name: "Save input" }));
    // Duplicating an earlier step shifts the binding's source reference with it.
    fireEvent.click(screen.getByRole("button", { name: "Step 1: Research news" }));
    fireEvent.click(inspector.getByRole("button", { name: "Duplicate" }));
    const tasks = JSON.parse(screen.getByTestId("payload").textContent || "[]");
    expect(tasks).toHaveLength(4);
    expect(tasks[3].inputs[0].source.step).toBe(2);
    expect(tasks[3].inputs[0].name).toBe("topic");
  });

  it("reports advisory binding problems that block saving", () => {
    const advisoryLibrary: LibraryTask[] = [
      { id: "research", name: "Research news" },
      { id: "write", name: "Write briefing" },
    ];
    const tasks: WorkflowTask[] = [
      { id: "research", name: "Research news", primaryAgent: "Researcher" },
      { id: "write", name: "Write briefing", inputs: [
        { name: "bad name", type: "string", source: { step: 0, field: "answer" } },
        { name: "dup", type: "string", source: { step: 0, field: "answer" } },
        { name: "dup", type: "string", source: { step: 0, field: "answer" } },
        { name: "later", type: "string", source: { step: 5, field: "answer" } },
        { name: "wrong", type: "number", source: { step: 0, field: "answer" } },
        { name: "nopath", type: "object", source: { step: 0, field: "structured" } },
        { name: "unknown", type: "string", source: { step: 0, field: "secret" } },
        { name: "withpath", type: "string", source: { step: 0, field: "answer", path: "x" } },
        { name: "longpath", type: "object", source: { step: 0, field: "structured", path: "a".repeat(257) } },
      ] },
    ];
    const issues = workflowIssues(tasks, advisoryLibrary, false);
    expect(issues[1]).toContain("needs a name of letters, digits and underscores");
    expect(issues[1]).toContain("repeats the name dup");
    expect(issues[1]).toContain("must bind from an earlier step");
    expect(issues[1]).toContain("must be string");
    expect(issues[1]).toContain("needs a structured field path");
    expect(issues[1]).toContain("binds from an output the runtime does not produce");
    expect(issues[1]).toContain("cannot carry a path");
    expect(issues[1]).toContain("path is longer than the saved contract allows");
    const overLimit: WorkflowTask[] = [{ id: "research", name: "Research news", inputs:
      Array.from({ length: 9 }, (_, index) => ({
        name: `input_${index}`, type: "string", source: { step: 0, field: "answer" },
      })) }];
    expect(workflowIssues(overLimit, advisoryLibrary, false)[0]).toContain("At most 8 input bindings");
    const conditionalSource: WorkflowTask[] = [
      { id: "check", name: "Check" },
      { id: "research", name: "Research news", when: { source_step: 0, field: "ready", equals: true }, else_task_id: "check" },
      { id: "write", name: "Write briefing", inputs: [
        { name: "topic", type: "string", source: { step: 1, field: "answer" } },
      ] },
    ];
    const conditionalLibrary: LibraryTask[] = [
      { id: "check", name: "Check", verificationContract: { schema: {
        required: ["ready"], properties: { ready: { type: "boolean" } } } } },
      { id: "research", name: "Research news" },
      { id: "write", name: "Write briefing" },
    ];
    expect(workflowIssues(conditionalSource, conditionalLibrary, true)[2])
      .toContain("cannot bind from a conditional step");
    const valid: WorkflowTask[] = [
      { id: "research", name: "Research news" },
      { id: "write", name: "Write briefing", inputs: [
        { name: "topic", type: "string", source: { step: 0, field: "answer" } },
        { name: "refs", type: "array", required: false, source: { step: 0, field: "citations" } },
      ] },
    ];
    expect(workflowIssues(valid, advisoryLibrary, false)).toEqual([null, null]);
  });

  it("shows saved bindings read-only in the preview inspector", () => {
    render(<JobWorkflowCanvas readOnly startLabel="Manual start"
      tasks={[{ id: "search", name: "Research news" }, {
        id: "brief", name: "Write briefing", primaryAgent: "Writer",
        inputs: [{ name: "topic", type: "string", source: { step: 0, field: "answer" }, required: true }],
      }]}
      library={library} libraryState="ready" onChange={() => {}} onRetry={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Step 2: Write briefing" }));
    const inspector = within(screen.getByLabelText("Step inspector"));
    expect(inspector.getByText("← Step 1 · Answer")).toBeTruthy();
    expect(inspector.queryByRole("button", { name: "Add input" })).toBeNull();
    expect(inspector.queryByRole("button", { name: "Remove input topic" })).toBeNull();
    expect(inspector.queryByText("No values are bound from earlier steps.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Step 1: Research news" }));
    expect(screen.getByText("No values are bound from earlier steps.")).toBeTruthy();
  });
});
