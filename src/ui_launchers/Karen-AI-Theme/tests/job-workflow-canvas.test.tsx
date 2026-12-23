import React from "react";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { JobWorkflowCanvas, type WorkflowTask } from "@/components/automation/JobWorkflowCanvas";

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
