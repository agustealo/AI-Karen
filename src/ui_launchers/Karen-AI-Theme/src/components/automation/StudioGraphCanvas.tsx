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
import { Bot, Flag, Layers, Lock } from "lucide-react";
import type { WorkflowTask } from "@/components/automation/JobWorkflowCanvas";

type StepNodeData = {
  stepIndex: number;
  title: string;
  agent?: string;
  inputCount: number;
  hasCondition: boolean;
  selected: boolean;
  readOnly: boolean;
};

function StudioStepNode({ data }: NodeProps<Node<StepNodeData>>) {
  return (
    <div
      className={`w-[224px] min-h-[80px] rounded-[10px] border bg-card p-3 text-left shadow-sm transition-colors ${
        data.selected
          ? "border-primary ring-2 ring-primary/25"
          : "border-border hover:border-primary/50"
      }`}
    >
      <Handle
        type="target"
        position={Position.Left}
        className="!h-3 !w-3 !border-2 !border-background !bg-primary"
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
                {data.inputCount} {data.inputCount === 1 ? "input" : "inputs"}
              </span>
            )}
            {data.hasCondition && (
              <span className="inline-flex items-center gap-1 rounded bg-muted px-1.5 py-0.5">
                <Flag className="h-2.5 w-2.5" /> conditional
              </span>
            )}
          </div>
        </div>
      </div>
      <Handle
        type="source"
        position={Position.Right}
        className="!h-3 !w-3 !border-2 !border-background !bg-primary"
      />
    </div>
  );
}

const nodeTypes = { studioStep: StudioStepNode };

export function StudioGraphCanvas({
  tasks,
  selectedIndex,
  onSelectStep,
  readOnly = false,
  supportsGraphPositions = false,
}: {
  tasks: WorkflowTask[];
  selectedIndex: number;
  onSelectStep?: (index: number) => void;
  readOnly?: boolean;
  supportsGraphPositions?: boolean;
}) {
  const { nodes, edges } = useMemo(() => {
    const builtNodes: Node<StepNodeData>[] = tasks.map((task, idx) => ({
      id: `step-${idx}`,
      type: "studioStep",
      position: { x: idx * 272 + 24, y: task.when ? 132 : 48 },
      draggable: supportsGraphPositions && !readOnly,
      data: {
        stepIndex: idx,
        title: task.name,
        agent: task.primaryAgent,
        inputCount: task.inputs?.length ?? 0,
        hasCondition: Boolean(task.when),
        selected: idx === selectedIndex,
        readOnly,
      },
    }));

    const builtEdges: Edge[] = [];
    tasks.forEach((task, idx) => {
      if (idx > 0 && !task.when) {
        builtEdges.push({
          id: `seq-${idx - 1}-${idx}`,
          source: `step-${idx - 1}`,
          target: `step-${idx}`,
          type: "smoothstep",
        });
      }
      if (task.when) {
        builtEdges.push({
          id: `cond-${task.when.source_step}-${idx}`,
          source: `step-${task.when.source_step}`,
          target: `step-${idx}`,
          label: `if ${task.when.field} = ${String(task.when.equals)}`,
          animated: true,
        });
      }
      for (const binding of task.inputs ?? []) {
        builtEdges.push({
          id: `bind-${binding.source.step}-${idx}-${binding.name}`,
          source: `step-${binding.source.step}`,
          target: `step-${idx}`,
          label: binding.name,
          style: { strokeDasharray: "4 3" },
        });
      }
    });

    return { nodes: builtNodes, edges: builtEdges };
  }, [tasks, selectedIndex, readOnly, supportsGraphPositions]);

  return (
    <div
      className="relative h-[320px] w-full overflow-hidden rounded-lg border border-border bg-background"
      style={{ width: "100%", height: 320 }}
      data-testid="studio-graph-canvas"
    >
      <div className="pointer-events-none absolute left-3 top-2 z-10 flex flex-wrap gap-2 text-[11px] text-muted-foreground">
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
      </div>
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
        proOptions={{ hideAttribution: true }}
      >
        <Background variant={BackgroundVariant.Dots} gap={20} size={1} />
        <Controls showInteractive={false} />
        <MiniMap pannable zoomable className="!bg-card !border !border-border" />
      </ReactFlow>
    </div>
  );
}
