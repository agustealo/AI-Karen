import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const read = (path: string): string =>
  readFileSync(resolve(process.cwd(), path), "utf8");

const consumer = read("src/components/chat/copilotkit/KarenCopilotConsumerChat.tsx");
const shell = read("src/components/chat/copilotkit/KarenCopilotChat.tsx");
const catalog = read("src/components/chat/KarenComposerRuntimeCatalog.tsx");
const rail = read("src/components/chat/copilotkit/KarenCopilotVerifiedRail.tsx");
const controller = read("src/components/chat/copilotkit/KarenCopilotControlledChat.tsx");
const styles = read("src/app/kari-os.css");

describe("native composer model controls and selected response context", () => {
  it("mounts model controls in the native composer and retains the separate evidence rail", () => {
    const chatMount = consumer.indexOf("<KarenCopilotChat\n");
    expect(chatMount).toBeGreaterThan(0);
    expect(consumer.slice(0, chatMount)).not.toContain('data-testid="karen-copilot-model-discovery"');
    expect(consumer.slice(chatMount)).toContain("modelControls={");
    expect(consumer.slice(chatMount)).toContain('data-testid="karen-copilot-model-discovery"');

    expect(shell).toContain('className="flex min-h-0 min-w-0 flex-1 flex-col lg:flex-row"');
    expect(shell).toContain('data-testid="karen-copilot-conversation-column"');
    expect(shell).not.toMatch(/\{modelControls\}\s*<KarenCopilotControlledChat/);
    expect(shell).toContain("modelControls={modelControls}");
    expect(controller).toContain("addMenuButton: KarenComposerAddMenu");
    expect(controller).toContain('<div data-testid="karen-composer-native-controls"');
    expect(controller).toContain("{modelControls}");
    expect(shell).toMatch(/<\/div>\s*<KarenCopilotVerifiedRail \/>/);
    expect(shell).toContain("<KarenCopilotPinnedDock />");
  });

  it("preserves responsive context while using a compact composer disclosure", () => {
    expect(consumer).toContain('aria-label="Conversation model preferences"');
    expect(catalog).toContain("<PopoverTrigger asChild>");
    expect(catalog).toContain('data-testid="karen-composer-model-menu"');
    expect(catalog).toContain("Model settings:");
    expect(rail).toMatch(/className=\{desktopOpen\s*\? "hidden h-full min-h-0 w-\[19rem\] shrink-0 overflow-y-auto border-l border-border\/70 bg-background\/45 lg:block xl:w-\[21rem\] 2xl:w-\[22rem\]"\s*:\s*"hidden h-full min-h-0 w-11 shrink-0 border-l border-border\/70 bg-background\/45 lg:flex lg:flex-col lg:items-center lg:py-3"\}/);
    expect(rail).toContain('aria-label="Show response context"');
    expect(rail).toContain('aria-label="Hide response context"');
    expect(rail).toContain('data-testid="karen-copilot-mobile-intelligence"');
    expect(rail).toContain('lg:hidden');
    expect(rail).toContain('className="order-first w-full shrink-0');
    expect(rail).toContain("Evidence linked to the selected saved response");
    expect(styles).not.toContain('[data-kari-root][data-testid="karen-copilot-consumer-chat"] [data-testid="karen-copilot-model-discovery"]');
  });

  it("keeps visible backend-authorized provider/model choices with diagnostics secondary", () => {
    expect(catalog).toContain("Provider / Model");
    expect(catalog).toContain('aria-label="Search available models"');
    expect(catalog).toContain('aria-label="Choose a model"');
    expect(catalog).toContain("isRuntimeProviderOperational(provider)");
    expect(catalog).toContain("model.available === true");
    expect(catalog).not.toContain("Advanced provider details");
    expect(catalog).toContain("model.chat_enabled !== false");
    expect(catalog).toContain("Refresh models");
    expect(catalog).toContain("Configure providers");
    expect(catalog).not.toContain("providerRegistryFallback");
    expect(consumer).toContain("disabled={runBusy}");
    expect(consumer).toContain("preferredProvider={modelRequest?.provider ?? null}");
    expect(consumer).toContain("preferredModel={modelRequest?.model ?? null}");
  });
});
