import React from "react";
import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

import { StudioWorkflowToolbar } from "@/components/automation/StudioWorkflowToolbar";

describe("KAS-UX-04C StudioWorkflowToolbar", () => {
  it("protects execution when a saved workflow has unsaved changes and enables Run/Schedule when clean", () => {
    const onRun = vi.fn();
    const onSchedule = vi.fn();
    const onSave = vi.fn();

    const { rerender } = render(
      <StudioWorkflowToolbar
        mode="edit"
        name="Daily briefing"
        description="Summarizes daily news."
        nameInputId="edit-job-name"
        descriptionInputId="edit-job-desc"
        revision="rev-3"
        isDirty={true}
        isBusy={false}
        isRunning={false}
        hasConflict={false}
        hasInvalidSteps={false}
        saveLabel="Save changes"
        saveDisabled={false}
        canRun={true}
        canSchedule={true}
        canExport={true}
        canImport={true}
        canDelete={true}
        onNameChange={vi.fn()}
        onDescriptionChange={vi.fn()}
        onSave={onSave}
        onRun={onRun}
        onSchedule={onSchedule}
        onExport={vi.fn()}
        onImport={vi.fn()}
        onNewDraft={vi.fn()}
        onDelete={vi.fn()}
      />
    );

    expect(screen.getByText("Unsaved changes")).toBeTruthy();
    expect(screen.getByText("Revision rev-3")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Run workflow" })).toHaveProperty("disabled", true);
    expect(screen.getByRole("button", { name: "Schedule workflow" })).toHaveProperty("disabled", true);
    expect(screen.getByText(/Save your changes before running/i)).toBeTruthy();

    // Description is collapsed by default for saved workflows and expands on click
    expect(screen.queryByLabelText("Description")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Description/i }));
    expect(screen.getByLabelText("Description")).toBeTruthy();

    // Once saved (isDirty=false), Run and Schedule become enabled
    rerender(
      <StudioWorkflowToolbar
        mode="edit"
        name="Daily briefing"
        description="Summarizes daily news."
        nameInputId="edit-job-name"
        descriptionInputId="edit-job-desc"
        revision="rev-4"
        isDirty={false}
        isBusy={false}
        isRunning={false}
        hasConflict={false}
        hasInvalidSteps={false}
        saveLabel="Save changes"
        saveDisabled={true}
        canRun={true}
        canSchedule={true}
        canExport={true}
        canImport={true}
        canDelete={true}
        onNameChange={vi.fn()}
        onDescriptionChange={vi.fn()}
        onSave={onSave}
        onRun={onRun}
        onSchedule={onSchedule}
        onExport={vi.fn()}
        onImport={vi.fn()}
        onNewDraft={vi.fn()}
        onDelete={vi.fn()}
      />
    );

    const runBtn = screen.getByRole("button", { name: "Run workflow" });
    const scheduleBtn = screen.getByRole("button", { name: "Schedule workflow" });
    expect(runBtn).toHaveProperty("disabled", false);
    expect(scheduleBtn).toHaveProperty("disabled", false);
    fireEvent.click(runBtn);
    fireEvent.click(scheduleBtn);
    expect(onRun).toHaveBeenCalledTimes(1);
    expect(onSchedule).toHaveBeenCalledTimes(1);
  });

  it("shows New draft state with Description expanded and surfaces invalid steps", () => {
    render(
      <StudioWorkflowToolbar
        mode="new"
        name=""
        description=""
        nameInputId="job-name"
        descriptionInputId="job-desc"
        isDirty={false}
        isBusy={false}
        isRunning={false}
        hasConflict={false}
        hasInvalidSteps={true}
        saveLabel="Save job definition"
        saveDisabled={true}
        canRun={false}
        canSchedule={false}
        canExport={false}
        canImport={true}
        canDelete={false}
        onNameChange={vi.fn()}
        onDescriptionChange={vi.fn()}
        onSave={vi.fn()}
        onImport={vi.fn()}
      />
    );

    expect(screen.getByText("New draft")).toBeTruthy();
    expect(screen.getByText("Invalid steps")).toBeTruthy();
    expect(screen.getByLabelText("Description")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Run workflow" })).toBeNull();
  });
});
