"use client";

import SourceList from "@/components/chat/SourceList";

/**
 * CopilotKit v2 assistant-message slot for backend-attested saved CUSTOM events.
 * CopilotKit owns text/toolbar/scroll/composer; existing Karen presentation
 * components own visuals. The backend alone owns execution, evidence and storage.
 */
import {
  CopilotChatAssistantMessage,
  CopilotChatToolCallsView,
  CopilotChatUserMessage,
} from "@copilotkit/react-core/v2";
import { useAuth } from "@/lib/useAuth";
import { KarenResponseFeedback } from "./KarenResponseFeedback";
import { KarenBrowserSpeechPlayback } from "@/components/chat/KarenBrowserSpeechPlayback";
import { createContext, useCallback, useContext, useLayoutEffect, useRef, useState } from "react";
import { apiClient, captureApiPrincipalScope, isCurrentApiPrincipalScope } from "@/lib/api";
import type { ApiPrincipalScope } from "@/lib/api";
import { AUTH_INVALIDATED_EVENT, AUTH_USER_UPDATED_EVENT } from "@/lib/auth-events";
import type { ComponentProps, ReactNode } from "react";
import type { AgentStepEvent } from "@/lib/types";

import {
  parseKarenPresentation,
  isPublicSourceUrl,
  type KarenPresentationEnvelope,
} from "@/components/chat/KarenPresentationRegistry";
import { KarenSafePresentation } from "@/components/chat/KarenSafePresentation";
import {
  KarenExecutionNotice,
  KarenResponseIntegrity,
  KarenRestoredExecutionReceipt,
} from "@/components/chat/KarenVerifiedReceipts";
import {
  KarenPluginManagementPreflight,
  parsePluginManagementPreflight,
} from "@/components/chat/KarenPluginManagementPreflight";
import {
  KarenAutomationProposalCard,
  KarenAutomationReceiptCard,
  parseAutomationProposal,
  parseAutomationReceipt,
  parseStandaloneTaskProposal,
  parseStandaloneTaskSaveReceipt,
  KarenStandaloneTaskProposalCard,
  KarenStandaloneTaskSaveReceiptCard,
} from "@/components/chat/KarenAutomationCards";

type VerifiedPart =
  | { type: "presentation"; value: KarenPresentationEnvelope }
  | { type: "citations"; value: { urls: string[] } }
  | { type: "attachment_history"; value: { user_message_id: string; attachment_count: number } }
  | { type: "receipt"; value: Record<string, unknown> }
  | { type: "integrity"; value: Record<string, unknown> }
  | { type: "plugin_management"; value: Record<string, unknown> }
  | { type: "automation_proposal"; value: Record<string, unknown> }
  | { type: "automation_receipt"; value: Record<string, unknown> }
  | { type: "standalone_task_proposal"; value: Record<string, unknown> }
  | { type: "standalone_task_save_receipt"; value: Record<string, unknown> }
  | { type: "agent_step"; value: AgentStepEvent; sequence: number };
export type VerifiedHistoryParts = ReadonlyMap<string, readonly VerifiedPart[]>;

const ALLOWED_RECEIPT = new Set([
  "requested_provider", "requested_model", "actual_provider", "actual_model",
  "response_source", "runtime_engine", "degradation_reason",
  "degraded_mode", "fallback_level", "persona_id",
  "persona_selection_revision", "runtime_request_id",
]);
const ALLOWED_INTEGRITY = new Set([
  "output_truncated", "cortex_intent", "personal_recall_grounded", "evidence_source",
]);

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function validReceipt(value: unknown): value is Record<string, unknown> {
  if (!record(value) || Object.keys(value).some(key => !ALLOWED_RECEIPT.has(key))) return false;
  for (const key of ["actual_provider", "actual_model", "response_source"]) {
    if (typeof value[key] !== "string" ||
        !(value[key] as string).trim() || (value[key] as string).length > 200) return false;
  }
  // Match the runtime envelope grammar exactly. Legacy receipts omit this
  // field; a supplied value is a join key, not evidence of tool execution.
  if (Object.hasOwn(value, "runtime_request_id") && (
    typeof value.runtime_request_id !== "string" ||
    value.runtime_request_id.length < 1 || value.runtime_request_id.length > 128 ||
    /[^A-Za-z0-9_-]/.test(value.runtime_request_id)
  )) return false;
  // The runtime emits persona evidence only as a pair of a bounded
  // identifier and its nonnegative, JS-safe revision. A legitimate completed
  // run must not become unreplayable just because persona metadata exists.
  // Never use these fields to select a persona or grant runtime authority.
  const personaIdentity = Object.hasOwn(value, "persona_id");
  const personaRevision = Object.hasOwn(value, "persona_selection_revision");
  if (personaIdentity !== personaRevision) return false;
  if (personaIdentity && (
    typeof value.persona_id !== "string" ||
    !value.persona_id.trim() ||
    value.persona_id.length > 128 ||
    typeof value.persona_selection_revision !== "number" ||
    !Number.isSafeInteger(value.persona_selection_revision) ||
    value.persona_selection_revision < 0
  )) return false;
  // An automatic request has no explicitly requested provider or model.
  // Healthy responses may have no degradation reason or fallback level.
  // Null means absent for these optional fields, never for executor identity.
  const nullable = new Set([
    "requested_provider", "requested_model", "runtime_engine", "degradation_reason",
  ]);
  for (const [key, val] of Object.entries(value)) {
    if (["degraded_mode", "fallback_level", "persona_selection_revision"].includes(key)) continue;
    if (val === null && nullable.has(key)) continue;
    if (typeof val !== "string" || val.length > 200) return false;
  }
  return (value.degraded_mode === undefined || typeof value.degraded_mode === "boolean") &&
    (value.fallback_level === undefined || value.fallback_level === null ||
      (typeof value.fallback_level === "number" &&
       Number.isInteger(value.fallback_level) && value.fallback_level >= 0 &&
       value.fallback_level <= 100));
}

function validIntegrity(value: unknown): value is Record<string, unknown> {
  if (!record(value) || Object.keys(value).some(key => !ALLOWED_INTEGRITY.has(key))) return false;
  if (typeof value.output_truncated !== "boolean") return false;
  if (value.cortex_intent !== undefined && value.cortex_intent !== "memory.recall") return false;
  if (value.personal_recall_grounded !== undefined &&
      typeof value.personal_recall_grounded !== "boolean") return false;
  if (value.evidence_source !== undefined &&
      (typeof value.evidence_source !== "string" ||
       !["authorized_memory_evidence", "authorized_conversation_evidence"].includes(
         value.evidence_source))) return false;
  return value.output_truncated === true ||
    (value.cortex_intent === "memory.recall" &&
     typeof value.personal_recall_grounded === "boolean");
}

/**
 * Validate the complete backend-owned snapshot BEFORE SDK agent.setMessages().
 * Unknown events, duplicate receipts, unbound IDs and unsupported presentation
 * versions are hard errors. No "best-effort" partial transcript playback.
 */
function parseSavedAgentStep(value: Record<string, unknown>): {
  event: AgentStepEvent; sequence: number;
} | null {
  if (Object.keys(value).some(key => ![
    "step_id", "agent_id", "status", "event_type", "description", "run_id", "sequence",
  ].includes(key))) return null;
  const { step_id, agent_id, status, event_type, description, run_id, sequence } = value;
  if (typeof step_id !== "string" || !step_id.trim() || step_id.length > 128 ||
      typeof agent_id !== "string" || !agent_id.trim() || agent_id.length > 128 ||
      typeof event_type !== "string" || event_type.length > 64 ||
      typeof description !== "string" || description.length > 2000 ||
      typeof run_id !== "string" || !/^[A-Za-z0-9_-]{1,100}$/.test(run_id) ||
      typeof sequence !== "number" || !Number.isInteger(sequence) ||
      sequence < 1 || sequence > 2048 ||
      typeof status !== "string" ||
      !["running", "completed", "failed", "cancelled", "skipped"].includes(status)) {
    return null;
  }
  const type: AgentStepEvent["type"] = status === "completed"
    ? "agent_step_completed" : status === "failed" || status === "cancelled"
    ? "agent_step_failed" : status === "skipped"
    ? "agent_step_skipped" : "agent_step_started";
  return { sequence, event: {
    type, step_id,
    metadata: {
      agent_id, run_id, observed_status: status,
      event_type, description, sequence, response_source: "persisted_history",
    },
  } };
}

export function parseKarenVerifiedHistory(
  value: unknown, messages: ReadonlyArray<{ id: string; role: string }>,
): VerifiedHistoryParts {
  if (!Array.isArray(value) || value.length > 500 * 109) {
    throw new Error("Unsupported verified conversation events");
  }
  // The public parser must protect its own identity boundary, rather than
  // relying solely on the current history-gate caller's text validation.
  // Duplicate IDs would make a saved CUSTOM event ambiguous across turns.
  if (!Array.isArray(messages) || messages.length > 500) {
    throw new Error("Unsupported canonical conversation messages");
  }
  const knownIds = new Set<string>();
  for (const message of messages) {
    if (!record(message) || (message.role !== "user" && message.role !== "assistant") ||
      typeof message.id !== "string" || !message.id.trim() ||
      message.id.length > 200 || knownIds.has(message.id)) {
      throw new Error("Unsupported canonical conversation message identity");
    }
    knownIds.add(message.id);
  }
  const assistantIds = new Set(messages.filter(m => m.role === "assistant").map(m => m.id));
  const parts = new Map<string, VerifiedPart[]>();
  const messageOrder = new Map(messages.map((m, index) => [m.id, index]));
  const userIds = new Set(messages.filter(m => m.role === "user").map(m => m.id));
  const attachedUsers = new Set<string>();
  const counters = new Map<string, {
    presentation: number; receipt: number; integrity: number; pluginManagement: number;
    automationProposal: number; automationReceipt: number; standaloneTask: number; citations: number;
    attachments: number; steps: number; lastStepSequence: number; stepRunId: string | null;
    presentationIds: Set<string>;
  }>();
  for (const candidate of value) {
    if (!record(candidate) || Object.keys(candidate).some(
      key => !["type", "name", "messageId", "value"].includes(key)
    ) || candidate.type !== "CUSTOM" || typeof candidate.messageId !== "string" ||
      !assistantIds.has(candidate.messageId) || !record(candidate.value)) {
      throw new Error("Unsupported verified conversation event");
    }
    const name = candidate.name;
    const id = candidate.messageId;
    const seen = counters.get(id) || {
      presentation: 0, receipt: 0, integrity: 0, pluginManagement: 0,
      automationProposal: 0, automationReceipt: 0, standaloneTask: 0, citations: 0,
      attachments: 0, steps: 0, lastStepSequence: 0, stepRunId: null,
      presentationIds: new Set<string>(),
    };
    let part: VerifiedPart;
    if (name === "karen.presentation.v1") {
      const envelope = parseKarenPresentation(candidate.value);
      if (!envelope || ++seen.presentation > 6 ||
          seen.presentationIds.has(envelope.presentation_id)) {
        throw new Error("Unsupported verified presentation");
      }
      seen.presentationIds.add(envelope.presentation_id);
      part = { type: "presentation", value: envelope };
    } else if (name === "karen.verified_citations.v1") {
      const urls = candidate.value.urls;
      if (Object.keys(candidate.value).length !== 1 || !Array.isArray(urls) ||
          urls.length < 1 || urls.length > 50 || !urls.every(isPublicSourceUrl) ||
          new Set(urls).size !== urls.length || ++seen.citations > 1) {
        throw new Error("Unsupported verified citations");
      }
      part = { type: "citations", value: { urls: [...urls] } };
    } else if (name === "karen.verified_attachment_history.v1") {
      const { user_message_id, attachment_count } = candidate.value;
      if (Object.keys(candidate.value).length !== 2 ||
          typeof user_message_id !== "string" || !userIds.has(user_message_id) ||
          (messageOrder.get(user_message_id) ?? Infinity) >= (messageOrder.get(id) ?? -1) ||
          attachedUsers.has(user_message_id) ||
          typeof attachment_count !== "number" || !Number.isInteger(attachment_count) ||
          attachment_count < 1 || attachment_count > 12 || ++seen.attachments > 1) {
        throw new Error("Unsupported verified attachment history");
      }
      attachedUsers.add(user_message_id);
      part = { type: "attachment_history", value: { user_message_id, attachment_count } };
    } else if (name === "karen.execution_receipt.v1") {
      if (!validReceipt(candidate.value) || ++seen.receipt > 1) {
        throw new Error("Unsupported verified execution receipt");
      }
      part = { type: "receipt", value: candidate.value };
    } else if (name === "karen.response_integrity.v1") {
      if (!validIntegrity(candidate.value) || ++seen.integrity > 1) {
        throw new Error("Unsupported verified response integrity");
      }
      part = { type: "integrity", value: candidate.value };
    } else if (name === "karen.plugin_management_preflight.v1") {
      if (!parsePluginManagementPreflight(candidate.value) ||
          ++seen.pluginManagement > 1) {
        throw new Error("Unsupported verified plugin management status");
      }
      part = { type: "plugin_management", value: candidate.value };
    } else if (name === "karen.automation_proposal.v1") {
      if (!parseAutomationProposal(candidate.value) ||
          ++seen.automationProposal > 1) {
        throw new Error("Unsupported verified automation proposal");
      }
      part = { type: "automation_proposal", value: candidate.value };
    } else if (name === "karen.automation_receipt.v1") {
      if (!parseAutomationReceipt(candidate.value) ||
          ++seen.automationReceipt > 1) {
        throw new Error("Unsupported verified automation receipt");
      }
      part = { type: "automation_receipt", value: candidate.value };
    } else if (name === "karen.standalone_task_proposal.v1") {
      if (!parseStandaloneTaskProposal(candidate.value) || ++seen.standaloneTask > 1) {
        throw new Error("Unsupported verified standalone task proposal");
      }
      part = { type: "standalone_task_proposal", value: candidate.value };
    } else if (name === "karen.standalone_task_save_receipt.v1") {
      if (!parseStandaloneTaskSaveReceipt(candidate.value) || ++seen.standaloneTask > 1) {
        throw new Error("Unsupported verified standalone task save receipt");
      }
      part = { type: "standalone_task_save_receipt", value: candidate.value };
    } else if (name === "karen.agent_step.v1") {
      const observed = parseSavedAgentStep(candidate.value);
      if (!observed || ++seen.steps > 100 ||
          observed.sequence <= seen.lastStepSequence ||
          (seen.stepRunId !== null && seen.stepRunId !== candidate.value.run_id)) {
        throw new Error("Unsupported verified agent activity");
      }
      seen.lastStepSequence = observed.sequence;
      seen.stepRunId = candidate.value.run_id as string;
      part = { type: "agent_step", value: observed.event, sequence: observed.sequence };
    } else {
      throw new Error("Unsupported verified conversation event");
    }
    counters.set(id, seen);
    parts.set(id, [...(parts.get(id) || []), part]);
  }
  // Event arrival order is not conversation order. The intelligence rail must
  // identify the latest saved execution by canonical assistant message order,
  // even when the backend sends valid CUSTOM events in another sequence.
  // Include every canonical assistant message, including those without rich
  // events. Otherwise the rail can mistake an older turn with saved activity
  // for the latest assistant turn when the newest reply has no agent steps.
  return new Map(messages.filter(message => message.role === "assistant")
    .map(message => [message.id, parts.get(message.id) ?? []] as const));
}

const VerifiedHistoryContext = createContext<VerifiedHistoryParts>(new Map());
const VerifiedHistoryThreadContext = createContext<string | null>(null);
const FeedbackControlsContext = createContext(false);
const AutomationNavigationContext = createContext<{
  onOpenTasks?: () => void;
  onOpenCronJobs?: () => void;
}>({});

export function KarenVerifiedHistoryProvider({
  parts,
  children,
  conversationId = null,
  feedbackControlsEnabled = false,
  onOpenTasks,
  onOpenCronJobs,
}: {
  parts: VerifiedHistoryParts;
  children: ReactNode;
  conversationId?: string | null;
  feedbackControlsEnabled?: boolean;
  onOpenTasks?: () => void;
  onOpenCronJobs?: () => void;
}) {
  return (
    <VerifiedHistoryThreadContext.Provider value={conversationId}>
      <VerifiedHistoryContext.Provider value={parts}>
        <FeedbackControlsContext.Provider value={feedbackControlsEnabled}>
          <AutomationNavigationContext.Provider value={{ onOpenTasks, onOpenCronJobs }}>
            {children}
          </AutomationNavigationContext.Provider>
        </FeedbackControlsContext.Provider>
      </VerifiedHistoryContext.Provider>
    </VerifiedHistoryThreadContext.Provider>
  );
}

/**
 * Read-only projection of the most recent backend-validated execution receipt.
 * Never infer execution from a requested model, agent state or an empty event.
 */
export function useKarenLatestVerifiedExecution(): Record<string, unknown> | null {
  const verified = useContext(VerifiedHistoryContext);
  // Model attribution belongs to the latest canonical assistant turn.
  // Never display an older verified model as the executor of a newer reply.
  const latestParts = Array.from(verified.values()).at(-1) ?? [];
  const receipt = latestParts.find(part => part.type === "receipt");
  return receipt?.type === "receipt" ? receipt.value : null;
}

/**
 * Canonical ordered response selector. It exposes only attested saved parts
 * keyed to assistant message IDs, never SDK-local/optimistic activity.
 * The latest assistant turn is included even when it has no receipt so older
 * model attribution cannot be accidentally presented as the newest run.
 */
export function useKarenVerifiedResponseContext(): ReadonlyArray<{
  messageId: string;
  receipt: Record<string, unknown> | null;
  agentSteps: AgentStepEvent[];
  presentations: readonly KarenPresentationEnvelope[];
}> {
  const verified = useContext(VerifiedHistoryContext);
  return Array.from(verified.entries()).map(([messageId, parts]) => {
    const receiptPart = parts.find(part => part.type === "receipt");
    const lifecycle = new Map<string, AgentStepEvent>();
    for (const part of parts) {
      if (part.type !== "agent_step") continue;
      const agentId = part.value.metadata?.agent_id;
      if (typeof agentId !== "string") continue;
      lifecycle.set(JSON.stringify([agentId, part.value.step_id]), part.value);
    }
    return {
      messageId,
      receipt: receiptPart?.type === "receipt" ? receiptPart.value : null,
      agentSteps: Array.from(lifecycle.values()),
      // Already admitted by parseKarenVerifiedHistory; preserve the exact
      // bounded artifact envelope, its evidence_ref, and presentation_id.
      presentations: parts.filter(
        (part): part is Extract<VerifiedPart, { type: "presentation" }> =>
          part.type === "presentation",
      ).map(part => part.value),
    };
  });
}

/** Preserve the SDK's default assistant message (including its toolbar). */
/** Only saved, validated steps for the latest assistant turn populate the rail. */
export function useKarenLatestVerifiedAgentSteps(): AgentStepEvent[] {
  const verified = useContext(VerifiedHistoryContext);
  const latest = Array.from(verified.values()).at(-1) || [];
  const steps = latest.filter(
    (part): part is Extract<VerifiedPart, { type: "agent_step" }> =>
      part.type === "agent_step",
  );
  const lifecycle = new Map<string, AgentStepEvent>();
  for (const part of steps) {
    // A step identifier is only unique within its originating agent.
    // Do not collapse two separately observed agents into one timeline item.
    const agentId = part.value.metadata?.agent_id;
    if (typeof agentId !== "string") continue;
    lifecycle.set(JSON.stringify([agentId, part.value.step_id]), part.value);
  }
  return Array.from(lifecycle.values());
}

/** Speaker labels annotate native SDK content, not a second message renderer.
 *
 * Only the current authenticated account can supply a user display name.
 * Do not infer names from model prose or store a second per-message identity.
 */
function accountSpeakerLabel(value: unknown): string {
  if (typeof value !== "string") return "You";
  const normalized = value.trim().replace(/\s+/g, " ");
  return normalized.length > 0 && normalized.length <= 100 ? normalized : "You";
}

export function KarenCopilotUserMessage(
  props: ComponentProps<typeof CopilotChatUserMessage>,
) {
  const { user } = useAuth();
  const speaker = accountSpeakerLabel(user?.full_name);
  return (
    <div data-testid="karen-copilot-user-message" className="min-w-0 w-full">
      <p
        data-testid="karen-copilot-user-speaker"
        aria-label={`User: ${speaker}`}
        className="mb-1 px-1 text-right text-xs font-semibold text-muted-foreground"
      >
        {speaker}
      </p>
      {/* Native edit/branch callbacks are not a Karen conversation mutation
          contract. Keep the saved message immutable until one is verified. */}
      <CopilotChatUserMessage {...props}
        onEditMessage={undefined} editButton={undefined}
        onSwitchToBranch={undefined} branchNavigation={undefined}
        branchIndex={undefined} numberOfBranches={undefined} />
    </div>
  );
}

type HistoricalAttachmentText = {
  filename: string; mime_type: "text/plain"; size_bytes: number; text: string;
};

function parseHistoricalAttachmentText(value: unknown): HistoricalAttachmentText {
  if (!record(value) || Object.keys(value).length !== 4 ||
      typeof value.filename !== "string" ||
      !/^[A-Za-z0-9][A-Za-z0-9._+-]{0,159}$/.test(value.filename) ||
      !/\.(txt|md)$/i.test(value.filename) || value.mime_type !== "text/plain" ||
      typeof value.text !== "string" || value.text.length > 65536 ||
      !value.text.trim() || Array.from(value.text).some(char =>
        char.charCodeAt(0) < 32 && !["\n", "\r", "\t"].includes(char)) ||
      typeof value.size_bytes !== "number" || !Number.isInteger(value.size_bytes) ||
      value.size_bytes < 1 || value.size_bytes > 65536 ||
      new TextEncoder().encode(value.text).length !== value.size_bytes) {
    throw new Error("Invalid verified attachment response");
  }
  return {
    filename: value.filename, mime_type: "text/plain",
    size_bytes: value.size_bytes, text: value.text,
  };
}

function HistoricalAttachmentReadback({
  threadId, messageId, count, tenantId, userId,
}: { threadId: string; messageId: string; count: number; tenantId: string; userId: string }) {
  const [ordinal, setOrdinal] = useState(1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const [preview, setPreview] = useState<{ value: HistoricalAttachmentText; scope: ApiPrincipalScope } | null>(null);
  const pending = useRef<AbortController | null>(null);
  const live = useRef(false);

  const cancel = useCallback(() => {
    pending.current?.abort();
    pending.current = null;
    setBusy(false);
    setPreview(null);
    setError(false);
  }, []);

  useLayoutEffect(() => {
    live.current = true;
    // A credential revision change must discard even a same-account preview.
    window.addEventListener(AUTH_INVALIDATED_EVENT, cancel);
    window.addEventListener(AUTH_USER_UPDATED_EVENT, cancel);
    return () => {
      live.current = false;
      pending.current?.abort();
      pending.current = null;
      window.removeEventListener(AUTH_INVALIDATED_EVENT, cancel);
      window.removeEventListener(AUTH_USER_UPDATED_EVENT, cancel);
    };
  }, [cancel]);

  async function read(download: boolean) {
    if (pending.current || !live.current) return;
    setPreview(null);
    setError(false);
    const scope = captureApiPrincipalScope(tenantId, userId);
    if (!scope) {
      setError(true);
      return;
    }
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    const current = () => live.current && pending.current === controller &&
      !controller.signal.aborted && isCurrentApiPrincipalScope(scope);
    try {
      const value = parseHistoricalAttachmentText(await apiClient.readHistoricalAttachmentText(
        threadId, messageId, ordinal, scope, controller.signal,
      ));
      if (!current()) return;
      if (download) {
        // Never download cached preview bytes: this action has its own fresh authorization.
        const url = URL.createObjectURL(new Blob([value.text], { type: "text/plain;charset=utf-8" }));
        try {
          const anchor = document.createElement("a");
          anchor.href = url;
          anchor.download = value.filename;
          anchor.rel = "noopener";
          anchor.click();
        } finally {
          URL.revokeObjectURL(url);
        }
      } else {
        setPreview({ value, scope });
      }
    } catch {
      if (current()) setError(true);
    } finally {
      if (live.current && pending.current === controller) {
        pending.current = null;
        setBusy(false);
      }
    }
  }

  return (
    <div className="mt-2 space-y-2">
      <label className="block text-sm">
        Attachment
        <select aria-label="Historical attachment" value={ordinal}
          onChange={event => { cancel(); setOrdinal(Number(event.target.value)); }}
          className="ml-2 rounded border border-input bg-background px-2 py-1">
          {Array.from({ length: count }, (_, index) =>
            <option key={index + 1} value={index + 1}>Attachment {index + 1}</option>)}
        </select>
      </label>
      <div className="flex flex-wrap gap-2">
        <button type="button" disabled={busy} onClick={() => void read(false)}
          className="rounded border border-input px-3 py-1 text-sm">Preview text</button>
        <button type="button" disabled={busy} onClick={() => void read(true)}
          className="rounded border border-input px-3 py-1 text-sm">Download text</button>
        {(busy || preview) && <button type="button" onClick={cancel}
          className="rounded border border-input px-3 py-1 text-sm">{busy ? "Cancel" : "Close preview"}</button>}
      </div>
      {busy && <p role="status" className="text-xs">Checking current file access…</p>}
      {error && <p role="alert" className="text-xs">Attachment unavailable. Access or the original revision could not be verified.</p>}
      {preview && isCurrentApiPrincipalScope(preview.scope) && (
        <div className="space-y-1 rounded border border-border p-2">
          <p className="break-all text-sm font-medium">{preview.value.filename}</p>
          <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words text-xs">{preview.value.text}</pre>
        </div>
      )}
    </div>
  );
}

function HistoricalAttachments({ count, messageId }: { count: number; messageId: string }) {
  const threadId = useContext(VerifiedHistoryThreadContext);
  const { user, isAuthenticated, isLoading } = useAuth();
  const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
  const ready = threadId && uuid.test(threadId) && uuid.test(messageId) &&
    isAuthenticated && !isLoading && user?.tenant_id && user?.user_id;
  return (
    <section aria-label="Historical attachments" className="my-3 rounded-xl border border-border/70 p-3">
      <h3 className="font-semibold text-sm">Historical attachments</h3>
      <p className="text-sm">{count} originally submitted with this turn.</p>
      <p className="text-xs text-muted-foreground">{ready
        ? "Current file access is not verified. Each preview or download checks access again."
        : "Current file access is not verified. Preview and download are unavailable here."}</p>
      {ready && user && threadId && <HistoricalAttachmentReadback
        key={JSON.stringify([threadId, messageId, count, user.tenant_id, user.user_id])}
        threadId={threadId} messageId={messageId} count={count}
        tenantId={user.tenant_id} userId={user.user_id} />}
    </section>
  );
}

function AuthenticatedResponseFeedback({ threadId, messageId }: { threadId: string; messageId: string }) {
  const { user, isAuthenticated, isLoading } = useAuth();
  if (!isAuthenticated || isLoading || !user?.tenant_id || !user?.user_id) return null;
  return <KarenResponseFeedback key={JSON.stringify([threadId, messageId, user.tenant_id, user.user_id])}
    conversationId={threadId} messageId={messageId} tenantId={user.tenant_id} userId={user.user_id} />;
}

/**
 * Pinned SDK toolCallsView is rendered after native Markdown/tool calls and
 * before its toolbar. Keep the native tool renderer and add only the already
 * validated response parts; no new message store or execution path.
 */
function KarenCopilotResponseContent(props: ComponentProps<typeof CopilotChatToolCallsView>) {
  const parts = useContext(VerifiedHistoryContext).get(props.message.id) || [];
  const { onOpenTasks, onOpenCronJobs } = useContext(AutomationNavigationContext);
  const receiptPart = parts.find(part => part.type === "receipt");
  const receipt = receiptPart?.type === "receipt" ? receiptPart.value : null;
  // Stable order within each group; never render empty agent-step wrappers.
  // Agent steps remain owned by the response context rail.
  const indexed = parts.map((part, index) => ({ part, index }));
  const orderedParts = [
    ...indexed.filter(({ part }) =>
      part.type === "presentation" ||
      part.type === "attachment_history" ||
      part.type === "plugin_management" ||
      part.type === "automation_proposal" ||
      part.type === "automation_receipt" ||
      part.type === "standalone_task_proposal" ||
      part.type === "standalone_task_save_receipt"),
    ...indexed.filter(({ part }) => part.type === "citations"),
    ...indexed.filter(({ part }) => part.type === "integrity"),
  ];
  return (
    <>
      <CopilotChatToolCallsView {...props} />
      {orderedParts.map(({ part, index }) => (
        <div key={index} data-testid="karen-copilot-verified-part">
          {part.type === "presentation" &&
            <KarenSafePresentation data={part.value} />}
          {part.type === "citations" &&
            <section aria-label="Previously verified citations">
              <SourceList verifiedUrls={part.value.urls} />
            </section>}
          {part.type === "attachment_history" &&
            <HistoricalAttachments count={part.value.attachment_count} messageId={props.message.id} />}
          {part.type === "integrity" &&
            <KarenResponseIntegrity data={part.value} />}
          {part.type === "plugin_management" &&
            <KarenPluginManagementPreflight data={part.value} />}
          {part.type === "automation_proposal" &&
            <KarenAutomationProposalCard data={part.value} />}
          {part.type === "standalone_task_proposal" &&
            <KarenStandaloneTaskProposalCard data={part.value} />}
          {part.type === "standalone_task_save_receipt" &&
            <KarenStandaloneTaskSaveReceiptCard data={part.value} />}
          {part.type === "automation_receipt" &&
            <KarenAutomationReceiptCard
              data={part.value}
              onOpenTasks={onOpenTasks}
              onOpenCronJobs={onOpenCronJobs}
            />}
        </div>
      ))}
      {receipt && <KarenExecutionNotice data={receipt} />}
    </>
  );
}

export function KarenCopilotAssistantMessage(
  props: ComponentProps<typeof CopilotChatAssistantMessage>,
) {
  const parts = useContext(VerifiedHistoryContext).get(props.message.id) || [];
  const feedbackEnabled = useContext(FeedbackControlsContext);
  const threadId = useContext(VerifiedHistoryThreadContext);
  const receiptPart = parts.find(part => part.type === "receipt");
  const receipt = receiptPart?.type === "receipt" ? receiptPart.value : null;
  // Retain receipt access when the pinned SDK hides its text action toolbar.
  // CopilotKit still owns toolbar visibility, copy and native handlers.
  const latest = props.isLatest ?? props.messages?.[props.messages.length - 1]?.id === props.message.id;
  const toolbarShows = props.toolbarVisible !== false && Boolean(props.message.content?.trim()) &&
    !(props.isRunning && latest);
  return (
    <div data-testid="karen-copilot-assistant-message" className="min-w-0">
      <p
        data-testid="karen-copilot-assistant-speaker"
        aria-label="Assistant: Karen"
        className="mb-1 px-1 text-left text-xs font-semibold text-muted-foreground"
      >
        Karen
      </p>
      {/* Native optional buttons render when a callback OR slot is supplied.
          Neither is an authorized mutation/feedback contract. Speech stays
          with Karen's existing authenticated preference and playback owner. */}
      <CopilotChatAssistantMessage {...props}
        onRegenerate={undefined} regenerateButton={undefined}
        onThumbsUp={undefined} thumbsUpButton={undefined}
        onThumbsDown={undefined} thumbsDownButton={undefined}
        onReadAloud={undefined} readAloudButton={undefined}
        toolCallsView={KarenCopilotResponseContent} additionalToolbarItems={<>
        {props.additionalToolbarItems}
        <KarenBrowserSpeechPlayback key={props.message.id} message={props.message} compact />
        {feedbackEnabled && receipt && toolbarShows && threadId &&
          <AuthenticatedResponseFeedback threadId={threadId} messageId={props.message.id} />}
        {receipt && toolbarShows && <div data-testid="karen-copilot-verified-part">
          <KarenRestoredExecutionReceipt data={receipt} compact />
        </div>}
      </>} />
      {receipt && !toolbarShows && <div data-testid="karen-copilot-verified-part">
        <KarenRestoredExecutionReceipt data={receipt} />
      </div>}
    </div>
  );
}

/** CopilotKit v2 slots require the default component's static slot namespace. */
export const KarenCopilotAssistantSlot = Object.assign(
  KarenCopilotAssistantMessage, CopilotChatAssistantMessage,
);

/** Keep CopilotKit's user slot statics, toolbars and native render behavior. */
export const KarenCopilotUserSlot = Object.assign(
  KarenCopilotUserMessage, CopilotChatUserMessage,
);
