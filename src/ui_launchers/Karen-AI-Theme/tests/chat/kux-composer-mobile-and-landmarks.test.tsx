import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { KarenCopilotVoiceDock } from "@/components/chat/copilotkit/KarenCopilotVoiceDock";
import { KarenComposerRuntimeCatalog } from "@/components/chat/KarenComposerRuntimeCatalog";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const api = vi.hoisted(() => ({
  getVoiceEngineCatalog: vi.fn().mockResolvedValue({ contract_version: "1.0.0", engines: [] }),
  getVoiceSelection: vi.fn().mockResolvedValue({ voice: { engine_id: null, voice_id: null }, available: false }),
  setVoiceSelection: vi.fn(),
  getRuntimeProviderCatalog: vi.fn().mockResolvedValue({ providers: [] }),
  get: vi.fn().mockResolvedValue({ status: "unavailable", transcription_available: false }),
}));

vi.mock("@/lib/api", () => ({ apiClient: api }));
vi.mock("@/lib/useAuth", () => ({ useAuth: () => ({ user: null, isAuthenticated: false }) }));
vi.mock("@/components/chat/KarenBrowserDictationCapture", () => ({
  KarenBrowserDictationCapture: () => <button type="button">Optional browser microphone</button>,
}));

afterEach(() => {
  cleanup();
});

describe("KUX-03 mobile composer, landmarks, and Card Studio fail-closed contracts", () => {
  it("renders Voice options as a 44px accessible button without redundant overflowing Voice heading", () => {
    const port = { readText: () => "", writeText: vi.fn() };
    render(
      <KarenCopilotVoiceDock
        port={port}
        personaControls={<button type="button">Karen default</button>}
      />,
    );
    const toggle = screen.getByRole("button", { name: "Voice options" });
    expect(toggle.className).toContain("min-h-11");
    expect(toggle.className).toContain("min-w-11");
    expect(screen.queryByText(/^Voice$/)).toBeNull();

    // Toggling disclosure preserves mounted controls cleanly
    fireEvent.click(toggle);
    expect(screen.getByRole("button", { name: "Hide voice options" })).toBeTruthy();
  });

  it("gives the mobile composer model control enough width for Automatic without 5rem truncation", () => {
    render(
      <KarenComposerRuntimeCatalog
        selection={null}
        onSelectionChange={vi.fn()}
        disabled={false}
      />,
    );
    const btn = screen.getByRole("button", { name: "Model settings: Automatic" });
    expect(btn.className).not.toContain("max-w-[5rem]");
    expect(btn.className).toContain("max-w-[min(9.5rem,45vw)]");
  });

  it("removes nested main landmarks from dashboard plugin workspaces and guards Activity min-w-0", () => {
    const root = resolve(process.cwd(), "src");
    for (const rel of [
      "components/plugins/PluginOverviewPage.tsx",
      "components/plugins/PocketTTSWorkspace.tsx",
      "components/plugins/ContentIntelligenceWorkspace.tsx",
    ]) {
      const src = readFileSync(resolve(root, rel), "utf8");
      expect(src).not.toMatch(/<main[\s>]/);
    }

    const dashboard = readFileSync(resolve(root, "app/dashboard/page.tsx"), "utf8");
    expect(dashboard).toContain('SidebarInset className="karen-workspace-grid flex min-h-0 min-w-0 flex-1');

    const comms = readFileSync(resolve(root, "components/comms/CommsCenterPage.tsx"), "utf8");
    expect(comms).toContain('data-kari-root className="min-w-0 max-w-full space-y-6 pb-8"');

    const cardStudio = readFileSync(resolve(root, "components/card-studio/CardStudioWorkspace.tsx"), "utf8");
    expect(cardStudio).not.toContain("Promise.all([\n        listCardStudioCatalog()");
  });
});
