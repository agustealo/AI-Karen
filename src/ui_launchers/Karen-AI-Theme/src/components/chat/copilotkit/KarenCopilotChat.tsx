"use client";

import { CopilotKitProvider } from "@copilotkit/react-core/v2";
import type { ReactNode } from "react";
import { useAuth } from "@/lib/useAuth";
import { useFeedbackCapability } from "./useFeedbackCapability";
import { KarenCopilotHistoryGate } from "./KarenCopilotHistoryGate";
import { KarenCopilotControlledChat } from "./KarenCopilotControlledChat";
import { KarenCopilotVerifiedRail } from "./KarenCopilotVerifiedRail";
import { KarenCopilotPinnedDock } from "./KarenCopilotPinnedDock";
import { KarenPersonaSelector } from "../KarenPersonaSelector";
import { parseModelConnection } from "@/lib/chat-model-connection";

const CONVERSATION_UUID =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

/**
 * Native CopilotKit 1.79.1 messageFilter. The SDK keeps every saved message
 * visible, while only the current run message crosses the transport.
 * ChatRuntime reconstructs historical context from the authenticated,
 * tenant-owned conversation. Never trust client replay as prompt context.
 *
 * A tool-follow-up run remains subject to Karen's existing AG-UI input and
 * action gates. The SDK also repairs filtered tool-call pairs for transport.
 */
export const karenCanonicalRunMessageFilter = <T,>(messages: T[]): T[] =>
  messages.slice(-1);

/**
 * Canonical CopilotKit v2 chat shell, staged as the dashboard renderer on PR #585.
 * Runtime, authentication, saved history and execution receipts remain backend-owned.
 * The controlled view starts runs only on explicit user submission.
 * No claim of deployment or browser acceptance is made by this mount.
 */
export interface KarenCopilotChatProps {
  /** Canonical persisted conversation ID, obtained through SessionProvider. */
  conversationId: string;
  /** Optional user preference from Karen's backend-owned model catalog. */
  preferredProvider?: string | null;
  preferredModel?: string | null;
  personalCredentialId?: string | null;
  /** Authorized, session-scoped Agent Runtime handoff, not a routing command. */
  workspaceRunId?: string | null;
  onBusyChange?: (busy: boolean) => void;
  /** Consumer-owned runtime preference controls, rendered by the native composer slot. */
  modelControls?: ReactNode;
  fileExplorerPluginId?: string;
  onOpenAgents?: () => void;
  onOpenPlugins?: () => void;
  allowCapabilityInspection?: boolean;
  /** Canonical SessionProvider creation, available only in the full consumer workspace. */
  onStartNewConversation?: () => Promise<void>;
  onOpenTasks?: () => void;
  onOpenCronJobs?: () => void;
  onAutomationCommitted?: () => void;
}

export function KarenCopilotChat({
  conversationId,
  preferredProvider = null,
  preferredModel = null,
  personalCredentialId = null,
  workspaceRunId = null,
  onBusyChange,
  modelControls,
  onOpenAgents,
  onOpenPlugins,
  allowCapabilityInspection = false,
  fileExplorerPluginId,
  onStartNewConversation,
  onOpenTasks,
  onOpenCronJobs,
  onAutomationCommitted,
}: KarenCopilotChatProps) {
  const { user, isAuthenticated, isLoading } = useAuth();
  const feedbackEnabled = useFeedbackCapability(
    isAuthenticated && !isLoading && CONVERSATION_UUID.test(conversationId) ? user?.tenant_id : undefined,
    isAuthenticated && !isLoading && CONVERSATION_UUID.test(conversationId) ? user?.user_id : undefined,
    conversationId,
  );
  if (isLoading || !isAuthenticated || !user ||
      typeof user.user_id !== "string" || !user.user_id.trim() ||
      typeof user.tenant_id !== "string" || !user.tenant_id.trim()) {
    // Never retain another account's provider, agent, draft, or voice state.
    return <p role="status" className="text-sm text-muted-foreground">
      Authenticated conversation unavailable.
    </p>;
  }
  if (!CONVERSATION_UUID.test(conversationId)) {
    return (
      <p role="alert" className="text-sm text-destructive">
        Karen could not verify the conversation identity.
      </p>
    );
  }

  // Only a paired, bounded preference is forwarded. It is never a model
  // execution decision; ChatRuntime validates eligibility and reports actual
  // provider/model in its execution receipt.
  if ((preferredProvider === null) !== (preferredModel === null) ||
      (preferredProvider !== null && (!preferredProvider.trim() || preferredProvider.length > 100)) ||
      (preferredModel !== null && (!preferredModel.trim() || preferredModel.length > 200))) {
    return (
      <p role="alert" className="text-sm text-destructive">
        Karen could not validate the requested model.
      </p>
    );
  }
  if (workspaceRunId !== null &&
      (typeof workspaceRunId !== "string" || !/^[A-Za-z0-9_-]{1,100}$/.test(workspaceRunId))) {
    return <p role="alert" className="text-sm text-destructive">Invalid Agent Runtime workspace reference.</p>;
  }
  const modelConnection = preferredProvider !== null && preferredModel !== null
    ? parseModelConnection({
      scope: personalCredentialId === null ? "shared" : "personal",
      provider: preferredProvider.trim(), model: preferredModel.trim(), credential_id: personalCredentialId,
    }) : null;
  if ((preferredProvider !== null && !modelConnection) ||
      (personalCredentialId !== null && !modelConnection)) {
    return <p role="alert" className="text-sm text-destructive">Invalid or incompatible model connection.</p>;
  }
  // Model hints belong only to the explicit run gesture; a provider-level
  // default could silently replace an immutable recovered connection.
  const properties = {
    ...(workspaceRunId !== null ? { workspace_run_id: workspaceRunId } : {}),
  };
  const forwardedProperties = Object.keys(properties).length > 0 ? properties : undefined;

  const scopeKey = [user.tenant_id, user.user_id, conversationId].join(":");
  return (
    <section
      aria-label="Karen CopilotKit conversation"
      className="flex min-h-0 min-w-0 flex-1 flex-col bg-background text-foreground"
    >
      {/* The pinned SDK CSS must load in the real dashboard too, not only
          the gated acceptance pages. The webpack shim suppresses the SDK's
          incompatible Tailwind v4 import, so this is its sole CSS owner. */}
      <link rel="stylesheet" href="/vendor/copilotkit-v2.css" />
      <CopilotKitProvider key={scopeKey} runtimeUrl="/api/copilotkit" agentId="default"
        messageFilter={karenCanonicalRunMessageFilter}
        enableInspector={false} properties={forwardedProperties}>
        <KarenCopilotHistoryGate conversationId={conversationId}
          feedbackControlsEnabled={feedbackEnabled}
          onStartNewConversation={onStartNewConversation}
          onOpenTasks={onOpenTasks}
          onOpenCronJobs={onOpenCronJobs}
          onAutomationCommitted={onAutomationCommitted}>
          <div className="flex min-h-0 min-w-0 flex-1 flex-col lg:flex-row">
            <div data-testid="karen-copilot-conversation-column"
              className="flex min-h-0 min-w-0 flex-1 flex-col">
              <KarenCopilotControlledChat key={conversationId} conversationId={conversationId} onBusyChange={onBusyChange} onOpenAgents={onOpenAgents} fileExplorerPluginId={fileExplorerPluginId}
                modelControls={modelControls} onOpenPlugins={onOpenPlugins}
                modelConnection={modelConnection}
                workspaceRunId={workspaceRunId}
                allowCapabilityInspection={allowCapabilityInspection}
                personaControls={<KarenPersonaSelector onStartNewConversation={onStartNewConversation} />} />
            </div>
            <KarenCopilotVerifiedRail />
            <KarenCopilotPinnedDock />
          </div>
        </KarenCopilotHistoryGate>
      </CopilotKitProvider>
    </section>
  );
}
