"use client";

import React, { useMemo } from "react";
import {
  Background,
  BackgroundVariant,
  Controls,
  Handle,
  MiniMap,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { Bot, Flag, Layers, Lock, Plus } from "lucide-react";
import type { LibraryTask, WorkflowTask } from "@/components/automation/JobWorkflowCanvas";

type StepNodeData = {
  stepIndex: number;
  title: string;
  agent?: string;
  inputCount: number;
  inputNames: string[];
  conditionSummary?: string;
  alternateSummary?: string;
  selected: boolean;
  readOnly: boolean;
  onSelect?: (index: number) => void;
};

export type StudioProjectionOptions = {
  selectedIndex: number;
  readOnly: boolean;
  supportsGraphPositions: boolean;
  libraryById?: Map<string, LibraryTask>;
  onSelectStep?: (index: number) => void;
};

export type StudioProjection = {
  nodes: Node<StepNodeData>[];
  edges: Edge[];
};

/**
 * Project the saved workflow onto the spatial canvas exactly the way the
 * runtime executes it (job_service run loop): every step slot runs in index
 * order. A condition never branches the order — it only chooses which saved
 * task definition executes inside that slot (the step's own task on match,
 * the declared `else_task_id` task otherwise), so both outcomes are shown on
 * the slot node itself, and the source step may sit anywhere earlier in the
 * sequence (non-adjacent conditions are normal). Sequence edges are the real
 * control flow; `if` edges are decision dependencies that read an earlier
 * step's observed output; binding edges are typed data dependencies. Nothing
 * is animated: animation is reserved for real runtime activity, never for
 * static definitions.
 */
export function buildStudioProjection(
  tasks: WorkflowTask[],
  { selectedIndex, readOnly, supportsGraphPositions, libraryById, onSelectStep }: StudioProjectionOptions,
): StudioProjection {
  const nodes: Node<StepNodeData>[] = tasks.map((task, idx) => {
    // The alternate outcome the runtime substitutes into this slot when the
    // condition does not match. The backend rejects a condition without a
    // resolvable alternate, so every authoring state is named honestly.
    const alternateSummary = task.when
      ? task.else_task_id
        ? libraryById?.get(task.else_task_id)?.name || "Unavailable task"
        : "Choose a task"
      : undefined;
    return {
      id: `step-${idx}`,
      type: "studioStep",
      position: { x: idx * 272 + 24, y: task.when ? 132 : 48 },
      // Declared dimensions mirror the node's own CSS (`w-[224px]`,
      // `min-h-[80px]`): they are the honest first-paint estimate, and they
      // keep nodes visible in synchronous test environments, where React
      // Flow's ResizeObserver-based measurement cannot complete (the store's
      // domNode is not yet assigned while child effects run). They never pin
      // real layout: getNodeDimensions prioritizes `measured`, and the
      // observer re-measures rendered nodes — including wrapped, taller
      // badges — so handles and edges always align with actual content.
      width: 224,
      height: 80,
      draggable: supportsGraphPositions && !readOnly,
      data: {
        stepIndex: idx,
        title: task.name,
        agent: task.step_kind === "capability" ? "Governed capability" : task.primaryAgent,
        inputCount: task.inputs?.length ?? 0,
        inputNames: (task.inputs ?? []).map((input) => input.name),
        conditionSummary: task.when
          ? `If step ${task.when.source_step + 1} · ${task.when.field} = ${String(task.when.equals)}`
          : undefined,
        alternateSummary,
        selected: idx === selectedIndex,
        readOnly,
        onSelect: onSelectStep,
      },
    };
  });

  const edges: Edge[] = [];
  tasks.forEach((task, idx) => {
    // Control flow: the runtime walks every step slot in index order,
    // including conditional slots (a condition substitutes the definition,
    // it never skips the slot), so the sequence chain stays complete.
    if (idx > 0) {
      edges.push({
        id: `seq-${idx - 1}-${idx}`,
        source: `step-${idx - 1}`,
        target: `step-${idx}`,
        type: "smoothstep",
      });
    }
    // Decision dependency: this slot's definition decision reads an earlier
    // step's observed output — possibly several slots back (non-adjacent
    // sources are normal). Dashed and labeled, never animated — it does not
    // branch the execution order.
    if (task.when) {
      edges.push({
        id: `cond-${task.when.source_step}-${idx}`,
        source: `step-${task.when.source_step}`,
        target: `step-${idx}`,
        label: `if ${task.when.field} = ${String(task.when.equals)}`,
        style: { strokeDasharray: "6 3" },
        type: "smoothstep",
      });
    }
    // Typed data dependencies: dotted and labeled with the input's name.
    for (const binding of task.inputs ?? []) {
      edges.push({
        id: `bind-${binding.source.step}-${idx}-${binding.name}`,
        source: `step-${binding.source.step}`,
        target: `step-${idx}`,
        label: binding.name,
        style: { strokeDasharray: "2 4" },
        type: "smoothstep",
      });
    }
  });

  return { nodes, edges };
}

function StudioStepNode({ data }: NodeProps<Node<StepNodeData>>) {
  return (
    <button
      type="button"
      aria-pressed={data.selected}
      aria-label={`Step ${data.stepIndex + 1}: ${data.title}`}
      onClick={() => data.onSelect?.(data.stepIndex)}
      className={`w-[224px] min-h-[80px] rounded-[10px] border bg-card p-3 text-left shadow-sm transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary ${
        data.selected
          ? "border-primary ring-2 ring-primary/25"
          : "border-border hover:border-primary/50"
      }`}
    >
      {/* Fixed topology: connections are disabled, so ports render as
          non-interactive edge anchors — muted and hidden from assistive
          tech, never styled as connectable sockets. */}
      <Handle
        type="target"
        position={Position.Left}
        isConnectable={false}
        aria-hidden="true"
        className="!h-2.5 !w-2.5 !border-2 !border-background !bg-muted-foreground/60"
      />
      <div className="flex items-start gap-2.5">
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-muted text-muted-foreground">
          <Layers className="h-4 w-4" />
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex items-center justify-between gap-1 text-[11px] font-medium text-muted-foreground">
            <span>Step {data.stepIndex + 1}</span>
            {data.readOnly && <Lock className="h-3 w-3" aria-label="Read-only step" />}
          </div>
          <p className="truncate text-[14px] font-semibold text-foreground">{data.title}</p>
          {data.agent && (
            <p className="mt-0.5 flex items-center gap-1 truncate text-[12px] text-muted-foreground">
              <Bot className="h-3 w-3 shrink-0" /> {data.agent}
            </p>
          )}
          <div className="mt-1.5 flex flex-wrap gap-1.5 text-[11px] text-muted-foreground">
            {data.inputCount > 0 && (
              <span className="rounded bg-muted px-1.5 py-0.5">
                Uses {data.inputCount} {data.inputCount === 1 ? "input" : "inputs"} · {data.inputNames.join(", ")}
              </span>
            )}
            {data.conditionSummary && (
              <span className="inline-flex items-center gap-1 rounded bg-muted px-1.5 py-0.5">
                <Flag className="h-2.5 w-2.5" /> {data.conditionSummary}
              </span>
            )}
            {data.alternateSummary && (
              <span className="rounded bg-muted px-1.5 py-0.5">
                Otherwise · {data.alternateSummary}
              </span>
            )}
          </div>
        </div>
      </div>
      <Handle
        type="source"
        position={Position.Right}
        isConnectable={false}
        aria-hidden="true"
        className="!h-2.5 !w-2.5 !border-2 !border-background !bg-muted-foreground/60"
      />
    </button>
  );
}

const nodeTypes = { studioStep: StudioStepNode };

export function StudioGraphCanvas({
  tasks,
  selectedIndex,
  onSelectStep,
  onAddTask,
  readOnly = false,
  supportsGraphPositions = false,
  startLabel = "Manual start",
  libraryById,
}: {
  tasks: WorkflowTask[];
  selectedIndex: number;
  onSelectStep?: (index: number) => void;
  onAddTask?: () => void;
  readOnly?: boolean;
  supportsGraphPositions?: boolean;
  startLabel?: string;
  libraryById?: Map<string, LibraryTask>;
}) {
  const { nodes, edges } = useMemo(
    () =>
      buildStudioProjection(tasks, {
        selectedIndex,
        readOnly,
        supportsGraphPositions,
        libraryById,
        onSelectStep,
      }),
    // onSelectStep is a dependency on purpose: a stale handler would silently
    // target an outdated selection closure.
    [tasks, selectedIndex, readOnly, supportsGraphPositions, libraryById, onSelectStep],
  );

  const canvasRef = React.useRef<HTMLDivElement>(null);

  // Restore the focus handoff the legacy strip provided: when selection
  // changes from outside the canvas (e.g. "Steps needing attention"), move
  // focus to the selected step button. A no-op when focus is already there.
  React.useEffect(() => {
    if (selectedIndex < 0) return;
    const wrapper = canvasRef.current?.querySelector<HTMLElement>(`.react-flow__node[data-id="step-${selectedIndex}"]`);
    const button = wrapper?.querySelector("button");
    if (button && !button.contains(document.activeElement)) button.focus();
  }, [selectedIndex]);

  const hasConditional = tasks.some((task) => task.when);

  return (
    <div
      ref={canvasRef}
      className="relative h-full min-h-[520px] w-full flex-1 overflow-hidden bg-background"
      data-testid="studio-graph-canvas"
    >
      <div className="pointer-events-none absolute left-3 top-2 z-10 flex flex-wrap gap-2 text-[11px] text-muted-foreground">
        <span className="rounded border border-border bg-card/90 px-2 py-0.5 font-medium text-foreground">
          {startLabel}
        </span>
        {!supportsGraphPositions && (
          <span className="rounded border border-border bg-card/90 px-2 py-0.5">
            Ordered sequence projection
          </span>
        )}
        {readOnly && (
          <span className="rounded border border-border bg-card/90 px-2 py-0.5">
            Read-only inspection
          </span>
        )}
        {hasConditional && (
          <span className="rounded border border-border bg-card/90 px-2 py-0.5">
            Conditions choose the step&apos;s task · order stays sequential
          </span>
        )}
      </div>
      {!tasks.length && (
        <div className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center p-6">
          <div className="flex max-w-[280px] flex-col items-center gap-3 rounded-xl border border-dashed bg-card/95 px-5 py-6 text-center shadow-sm">
            <div className="rounded-lg bg-muted p-3 text-muted-foreground"><Layers className="size-6" /></div>
            <p className="text-sm font-semibold">{readOnly ? "No saved steps" : "Build your workflow"}</p>
            <p className="text-xs text-muted-foreground">{readOnly ? "No executable steps are available to inspect." : "Start with a saved task, then connect its outputs to later steps."}</p>
            {!readOnly && onAddTask && <button type="button" className="pointer-events-auto inline-flex items-center gap-2 rounded-md bg-primary px-3 py-2 text-sm font-medium text-primary-foreground focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2"
              onClick={onAddTask}><Plus className="size-4" /> Add first task</button>}
          </div>
        </div>
      )}
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        fitView
        nodesDraggable={supportsGraphPositions && !readOnly}
        nodesConnectable={false}
        elementsSelectable
        onNodeClick={(_, node) => {
          const idx = Number(node.id.replace("step-", ""));
          if (!Number.isNaN(idx)) onSelectStep?.(idx);
        }}
      >
        <Background variant={BackgroundVariant.Dots} gap={20} size={1} />
        <Controls showInteractive={false} />
        <MiniMap pannable zoomable className="!bg-card !border !border-border" />
      </ReactFlow>
    </div>
  );
}
