import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const root = resolve(process.cwd(), "src/components/chat");
const read = (file: string): string => readFileSync(resolve(root, file), "utf8");

describe("CopilotKit model request transport", () => {
  it("routes optional model requests only at the canonical explicit CopilotKit submission boundary", () => {
    const provider = read("copilotkit/KarenCopilotChat.tsx");
    const consumer = read("copilotkit/KarenCopilotConsumerChat.tsx");
    const controller = read("copilotkit/KarenCopilotControlledChat.tsx");
    expect(provider).toContain("provider: preferredProvider.trim(), model: preferredModel.trim(), credential_id: personalCredentialId");
    expect(provider).toContain("modelConnection={modelConnection}");
    expect(provider).not.toContain("preferred_llm_provider:");
    expect(provider).not.toContain("preferred_model:");
    expect(controller).toContain("preferred_llm_provider: modelConnection.provider");
    expect(controller).toContain("preferred_model: modelConnection.model");
    expect(controller).toContain("personal_credential_id: modelConnection.credential_id");
    expect(controller).toContain("model_connection_scope: modelConnection.scope");
    expect(controller).toContain("sameModelConnection(original, modelConnection)");
    expect(controller).toContain("copilotkit.runAgent(Object.keys(forwardedProps).length ? { agent, forwardedProps } : { agent })");
    expect(provider).toContain("workspace_run_id: workspaceRunId");
    expect(provider).toContain('runtimeUrl="/api/copilotkit"');
    expect(provider).toContain('agentId="default"');
    expect(consumer).toContain("preferredProvider={modelRequest?.provider ?? null}");
    expect(consumer).toContain("preferredModel={modelRequest?.model ?? null}");
    expect(consumer).toContain("personalCredentialId={modelRequest?.credentialId ?? null}");
    expect(consumer).toContain("workspaceRunId={workspaceRunId}");
    expect(consumer).toContain("onSelectionChange={handleModelRequest}");
  });

  it("discovers only backend-reported eligible providers without owning runtime selection", () => {
    const catalog = read("KarenComposerRuntimeCatalog.tsx");
    expect(catalog).toContain("Automatic routing (Karen default)");
    expect(catalog).toContain("model.available === true");
    expect(catalog).toContain("isRuntimeProviderOperational(provider)");
    expect(catalog).toContain('import { isRuntimeProviderOperational } from "@/lib/model-runtime-inventory";');
    expect(catalog).toContain("provider.configured === true");
    expect(catalog).toContain("provider.allowed_for_current_user !== false");
    expect(catalog).toContain("onSelectionChange(null)");
    expect(catalog).toContain("Automatic lets Karen choose an available model.");
    expect(catalog).not.toContain("Advanced provider details");
    expect(catalog).toContain("model.chat_enabled !== false");
    expect(catalog).not.toContain("/api/agent-runtime/catalog");
  });

  it("exposes provider and model choices without burying selection or fabricating backend readiness", () => {
    const consumer = read("copilotkit/KarenCopilotConsumerChat.tsx");
    const catalog = read("KarenComposerRuntimeCatalog.tsx");
    const dashboard = readFileSync(resolve(process.cwd(), "src/app/dashboard/page.tsx"), "utf8");
    const settings = readFileSync(resolve(process.cwd(), "src/components/settings/SettingsDialog.tsx"), "utf8");
    expect(consumer).toContain('aria-label="Conversation model preferences"');
    expect(consumer).toContain("onOpenProviders={onOpenProviderSettings}");
    expect(consumer).not.toContain('<details data-testid="karen-copilot-model-discovery"');
    expect(catalog).toContain('aria-label="Search available models"');
    expect(catalog).toContain('aria-label="Choose a model"');
    expect(catalog).toContain("onSelectionChange({ provider: provider.id, model: model.id })");
    expect(catalog).toContain("Configure providers");
    expect(catalog).toContain("Refresh models");
    expect(catalog).toContain("No selectable models are verified");
    expect(dashboard).toContain("onOpenProviderSettings={() => {");
    expect(dashboard).toContain("setSettingsInitialSection('model')");
    expect(settings).toContain("initialSection = 'behavior'");
    expect(settings).toContain("render: () => <ModelSettings />");
    const modelSettings = readFileSync(resolve(process.cwd(), "src/components/settings/ModelSettings.tsx"), "utf8");
    expect(modelSettings).toContain("Shared provider connections and shared API credentials are administered by your workspace.");
    expect(modelSettings).toContain("<PersonalModelCredentials");
    const personalCredentials = readFileSync(resolve(process.cwd(), "src/components/settings/PersonalModelCredentials.tsx"), "utf8");
    expect(personalCredentials).toContain("/api/settings/model/credentials");
    expect(personalCredentials).not.toContain("apiClient.put");
    expect(personalCredentials).not.toContain("canManageRuntime");
    expect(modelSettings).toContain("disabled={!canManageRuntime}");
    expect(modelSettings).toContain("Configured by administrator");
  });

  it("does not retain a dependency on retired assistant-ui transport", () => {
    const provider = read("copilotkit/KarenCopilotChat.tsx");
    const consumer = read("copilotkit/KarenCopilotConsumerChat.tsx");
    expect(provider).not.toContain("assistant-ui/");
    expect(consumer).not.toContain("assistant-ui/");
  });
});
