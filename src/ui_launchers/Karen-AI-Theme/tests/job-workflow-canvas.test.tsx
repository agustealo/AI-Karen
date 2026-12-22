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
    expect(tasks.map((task: WorkflowTask) => task.instructions)).toEqual(["Find sources", "Second only"]);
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
