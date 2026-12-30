"use client";

import React from "react";
import {
  AlertTriangle,
  CalendarClock,
  ChevronDown,
  ChevronUp,
  Download,
  FilePlus2,
  MoreHorizontal,
  Play,
  PlusCircle,
  Save,
  Trash2,
  Upload,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";

export interface StudioWorkflowToolbarProps {
  mode: "new" | "edit" | "readonly";
  name: string;
  description: string;
  nameInputId: string;
  descriptionInputId: string;
  namePlaceholder?: string;
  descriptionPlaceholder?: string;
  revision?: string | number | null;
  isDirty: boolean;
  isBusy: boolean;
  isRunning: boolean;
  hasConflict: boolean;
  hasInvalidSteps: boolean;
  statusNote?: string;
  saveLabel: string;
  saveDisabled: boolean;
  canRun: boolean;
  canSchedule: boolean;
  canExport: boolean;
  canImport: boolean;
  canDelete: boolean;
  onNameChange: (value: string) => void;
  onDescriptionChange: (value: string) => void;
  onSave: () => void;
  onRun?: () => void;
  onSchedule?: () => void;
  onExport?: () => void;
  onImport: () => void;
  onNewDraft?: () => void;
  onDelete?: () => void;
}

export function StudioWorkflowToolbar({
  mode,
  name,
  description,
  nameInputId,
  descriptionInputId,
  namePlaceholder = "e.g. Daily content pipeline",
  descriptionPlaceholder = "Describe the goal of this job.",
  revision,
  isDirty,
  isBusy,
  isRunning,
  hasConflict,
  hasInvalidSteps,
  statusNote,
  saveLabel,
  saveDisabled,
  canRun,
  canSchedule,
  canExport,
  canImport,
  canDelete,
  onNameChange,
  onDescriptionChange,
  onSave,
  onRun,
  onSchedule,
  onExport,
  onImport,
  onNewDraft,
  onDelete,
}: StudioWorkflowToolbarProps) {
  const isSaved = mode !== "new";
  const isReadOnly = mode === "readonly";
  // Keep description expanded for new drafts (required field) and collapsible for saved workflows to reclaim canvas space.
  const [descriptionOpen, setDescriptionOpen] = React.useState(!isSaved);

  React.useEffect(() => {
    setDescriptionOpen(!isSaved);
  }, [isSaved, nameInputId]);

  const executionBlockedByDraft = isSaved && isDirty;

  return (
    <div
      role="region"
      aria-label="Unified workflow toolbar"
      className="sticky top-0 z-30 rounded-xl border bg-card shadow-sm"
    >
      <div className="flex flex-col gap-2 px-3 py-2.5 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between sm:px-4">
        {/* Left: Workflow name + Description toggle */}
        <div className="flex w-full min-w-0 flex-wrap items-center gap-2 sm:w-auto sm:flex-1">
          {isReadOnly ? (
            <span className="truncate text-sm font-semibold">{name}</span>
          ) : (
            <div className="min-w-0 flex-1 sm:min-w-[180px] sm:max-w-[280px]">
              <Label htmlFor={nameInputId} className="sr-only">
                Job name
              </Label>
              <Input
                id={nameInputId}
                aria-label="Job name"
                placeholder={namePlaceholder}
                value={name}
                disabled={isBusy}
                onChange={(e) => onNameChange(e.target.value)}
                className="h-8 text-sm font-medium"
              />
            </div>
          )}

          <Button
            type="button"
            variant="ghost"
            size="sm"
            aria-expanded={descriptionOpen}
            aria-controls={`${descriptionInputId}-panel`}
            onClick={() => setDescriptionOpen((open) => !open)}
            className="h-8 gap-1 px-2 text-xs text-muted-foreground"
          >
            <span>Description</span>
            {descriptionOpen ? (
              <ChevronUp className="h-3.5 w-3.5" />
            ) : (
              <ChevronDown className="h-3.5 w-3.5" />
            )}
          </Button>
        </div>

        {/* Center: Save & Validation status */}
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          {hasConflict ? (
            <Badge variant="destructive" className="gap-1">
              <AlertTriangle className="h-3 w-3" />
              Conflict detected
            </Badge>
          ) : isRunning ? (
            <Badge variant="secondary">Running</Badge>
          ) : isReadOnly ? (
            <Badge variant="outline">Read-only</Badge>
          ) : isSaved ? (
            <>
              <Badge variant="outline">Revision {revision}</Badge>
              {isDirty ? (
                <Badge variant="secondary">Unsaved changes</Badge>
              ) : (
                <Badge variant="outline" className="text-muted-foreground">
                  Saved
                </Badge>
              )}
            </>
          ) : (
            <Badge variant="outline">New draft</Badge>
          )}

          {hasInvalidSteps && (
            <Badge variant="destructive" className="gap-1">
              <AlertTriangle className="h-3 w-3" />
              Invalid steps
            </Badge>
          )}
        </div>

        {/* Right: Primary actions (Save, Run, Schedule, More) */}
        <div className="flex flex-wrap items-center gap-1.5">
          {!isReadOnly && (
            <Button
              type="button"
              size="sm"
              className="h-8"
              onClick={onSave}
              disabled={saveDisabled}
            >
              {isSaved ? (
                <Save className="mr-1.5 h-3.5 w-3.5" />
              ) : (
                <PlusCircle className="mr-1.5 h-3.5 w-3.5" />
              )}
              {saveLabel}
            </Button>
          )}

          {isSaved && (
            <>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-8"
                aria-label="Run workflow"
                title={
                  executionBlockedByDraft
                    ? "Save changes before running this workflow"
                    : "Run saved workflow"
                }
                disabled={!canRun || executionBlockedByDraft}
                onClick={onRun}
              >
                <Play className="mr-1.5 h-3.5 w-3.5" />
                Run
              </Button>

              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-8"
                aria-label="Schedule workflow"
                title={
                  executionBlockedByDraft
                    ? "Save changes before scheduling this workflow"
                    : "Schedule saved workflow"
                }
                disabled={!canSchedule || executionBlockedByDraft}
                onClick={onSchedule}
              >
                <CalendarClock className="mr-1.5 h-3.5 w-3.5" />
                Schedule
              </Button>
            </>
          )}

          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                type="button"
                variant="outline"
                size="icon"
                className="h-8 w-8"
                aria-label="More workflow actions"
                disabled={isBusy}
              >
                <MoreHorizontal className="h-4 w-4" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-48">
              {isSaved && (
                <DropdownMenuItem
                  disabled={!canExport || executionBlockedByDraft}
                  onSelect={() => onExport?.()}
                >
                  <Download className="mr-2 h-4 w-4" />
                  Export template
                </DropdownMenuItem>
              )}
              <DropdownMenuItem
                disabled={!canImport}
                onSelect={() => onImport()}
              >
                <Upload className="mr-2 h-4 w-4" />
                Import template
              </DropdownMenuItem>
              {isSaved && onNewDraft && (
                <DropdownMenuItem
                  disabled={isBusy}
                  onSelect={() => onNewDraft()}
                >
                  <FilePlus2 className="mr-2 h-4 w-4" />
                  New workflow draft
                </DropdownMenuItem>
              )}
              {isSaved && onDelete && (
                <>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem
                    disabled={!canDelete}
                    onSelect={() => onDelete()}
                    className="text-destructive focus:text-destructive"
                  >
                    <Trash2 className="mr-2 h-4 w-4" />
                    Delete workflow
                  </DropdownMenuItem>
                </>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>

      {/* Expandable Description Panel */}
      {descriptionOpen && (
        <div
          id={`${descriptionInputId}-panel`}
          className="border-t bg-muted/20 px-3 py-2.5 sm:px-4"
        >
          <div className="space-y-1">
            <Label htmlFor={descriptionInputId} className="text-xs">
              Description
            </Label>
            {isReadOnly ? (
              <p className="text-xs text-muted-foreground">
                {description || "No description provided."}
              </p>
            ) : (
              <Textarea
                id={descriptionInputId}
                rows={1}
                className="min-h-[38px] text-sm"
                placeholder={descriptionPlaceholder}
                value={description}
                disabled={isBusy}
                onChange={(e) => onDescriptionChange(e.target.value)}
              />
            )}
          </div>
        </div>
      )}

      {/* Contextual status note (read-only explanation or dirty execution guard) */}
      {(statusNote || executionBlockedByDraft) && (
        <div className="border-t bg-muted/30 px-3 py-1.5 text-xs text-muted-foreground sm:px-4">
          {statusNote ??
            "Save your changes before running, scheduling, or exporting so execution matches this draft."}
        </div>
      )}
    </div>
  );
}
