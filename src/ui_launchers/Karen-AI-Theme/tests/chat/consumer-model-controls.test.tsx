import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { KarenComposerRuntimeCatalog } from "@/components/chat/KarenComposerRuntimeCatalog";

const api = vi.hoisted(() => ({
  getRuntimeProviderCatalog: vi.fn(),
  get: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ apiClient: api }));

const inventory = {
  catalog_version: "live",
  providers: [
    {
      id: "local-provider", label: "Local provider", enabled: true,
      configured: true, healthy: true, health: { status: "healthy" },
      allowed_for_current_user: true,
      models: [
        { id: "model-one", label: "Model one", available: true },
        { id: "retired", label: "Retired", available: false },
      ],
    },
    {
      id: "unconfigured", label: "Unconfigured provider", enabled: true,
      configured: false, healthy: false, health: { status: "unknown" },
      allowed_for_current_user: true,
      models: [{ id: "unverified", label: "Unverified", available: true }],
    },
    {
      id: "restricted", label: "Restricted provider", enabled: true,
      configured: true, healthy: true, health: { status: "healthy" },
      allowed_for_current_user: false,
      models: [{ id: "restricted-model", label: "Restricted", available: true }],
    },
  ],
};

beforeEach(() => {
  vi.clearAllMocks();
  api.getRuntimeProviderCatalog.mockResolvedValue(inventory);
  api.get.mockResolvedValue({ agents: [] });
});
afterEach(cleanup);

const openModels = () => fireEvent.click(screen.getByRole("button", { name: /^Model settings:/ }));

describe("consumer provider and model controls", () => {
  it("searches verified models without changing the request and forwards only an explicit pair", async () => {
    const change = vi.fn();
    render(<KarenComposerRuntimeCatalog selection={null} onSelectionChange={change} />);
    openModels();
    const model = await screen.findByRole("button", { name: "Model one (Local provider)" });
    expect(screen.getByRole("button", { name: "Automatic routing (Karen default)" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.queryByRole("button", { name: /Restricted|Retired|Unverified/ })).toBeNull();
    const search = screen.getByRole("searchbox", { name: "Search available models" });
    fireEvent.change(search, { target: { value: "not present" } });
    expect(screen.getByText("No models match your search.")).not.toBeNull();
    expect(change).not.toHaveBeenCalled();
    fireEvent.change(search, { target: { value: "local provider" } });
    fireEvent.click(screen.getByRole("button", { name: "Model one (Local provider)" }));
    expect(change).toHaveBeenLastCalledWith({ provider: "local-provider", model: "model-one" });
    expect(screen.queryByTestId("karen-composer-model-menu")).toBeNull();
    openModels();
    expect(api.getRuntimeProviderCatalog).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Automatic routing (Karen default)" }));
    expect(change).toHaveBeenLastCalledWith(null);
    expect(api.get).not.toHaveBeenCalled();
    expect(model).toBeTruthy();
  });

  it("keeps unconfigured and restricted providers out of chat and links to existing settings", async () => {
    const change = vi.fn();
    const setup = vi.fn();
    render(<KarenComposerRuntimeCatalog selection={null} onSelectionChange={change} onOpenProviders={setup} />);
    openModels();
    await screen.findByRole("button", { name: "Model one (Local provider)" });
    expect(screen.queryByText("Unconfigured provider")).toBeNull();
    expect(screen.queryByText("Restricted provider")).toBeNull();
    expect(screen.queryByText("Advanced provider details")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Configure providers" }));
    expect(setup).toHaveBeenCalledTimes(1);
    expect(change).not.toHaveBeenCalled();
    expect(api.get).not.toHaveBeenCalled();
  });

  it("hides unverified and degraded providers even if their catalog marks a model available", async () => {
    api.getRuntimeProviderCatalog.mockResolvedValueOnce({
      catalog_version: "live",
      providers: [{
        id: "degraded-remote", label: "Degraded remote", enabled: true, configured: true,
        healthy: false, health: { status: "degraded" }, allowed_for_current_user: true,
        models: [{ id: "model-claimed-ready", available: true }],
      }],
    });
    const change = vi.fn();
    render(<KarenComposerRuntimeCatalog selection={null} onSelectionChange={change} />);
    openModels();
    await screen.findByText(/No selectable models are verified/);
    expect(screen.queryByText("Degraded remote")).toBeNull();
    expect(screen.queryByRole("button", { name: /model-claimed-ready/ })).toBeNull();
    expect(change).not.toHaveBeenCalled();
  });

  it("revalidates a previously selected model on refresh instead of forwarding a stale pair", async () => {
    const change = vi.fn();
    api.getRuntimeProviderCatalog.mockResolvedValueOnce(inventory).mockResolvedValueOnce({
      ...inventory, providers: inventory.providers.filter((item) => item.id !== "local-provider"),
    });
    render(<KarenComposerRuntimeCatalog
      selection={{ provider: "local-provider", model: "model-one" }} onSelectionChange={change} />);
    openModels();
    await screen.findByRole("button", { name: "Model one (Local provider)" });
    fireEvent.click(screen.getByRole("button", { name: "Refresh models" }));
    await waitFor(() => expect(api.getRuntimeProviderCatalog).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(change).toHaveBeenCalledWith(null));
    expect(screen.queryByRole("button", { name: "Model one (Local provider)" })).toBeNull();
  });

  it("allows setup and retry without claiming availability when the backend catalog fails", async () => {
    api.getRuntimeProviderCatalog.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce(inventory);
    const change = vi.fn();
    const setup = vi.fn();
    render(<KarenComposerRuntimeCatalog selection={null} onSelectionChange={change} onOpenProviders={setup} />);
    openModels();
    await screen.findByText(/Runtime provider catalog unavailable/);
    expect(screen.queryByRole("button", { name: "Model one (Local provider)" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Refresh models" }));
    await screen.findByRole("button", { name: "Model one (Local provider)" });
    fireEvent.click(screen.getByRole("button", { name: "Configure providers" }));
    expect(setup).toHaveBeenCalledTimes(1);
    expect(change).not.toHaveBeenCalled();
  });

  it("does not invent a model when no healthy configured provider exists", async () => {
    api.getRuntimeProviderCatalog.mockResolvedValueOnce({
      catalog_version: "live",
      providers: inventory.providers.filter((entry) => entry.id === "unconfigured"),
    });
    const change = vi.fn();
    render(<KarenComposerRuntimeCatalog selection={null} onSelectionChange={change} />);
    openModels();
    await screen.findByText(/No selectable models are verified/);
    expect(screen.queryByRole("button", { name: /Unverified/ })).toBeNull();
    expect(change).not.toHaveBeenCalled();
  });

  it("does not list provider or models excluded by administrator chat controls even with contradictory availability", async () => {
    api.getRuntimeProviderCatalog.mockResolvedValueOnce({
      catalog_version: "live",
      providers: [
        {
          id: "hidden-provider", label: "Hidden Cloud", enabled: true,
          chat_enabled: false, configured: true, healthy: true,
          health: { status: "healthy" }, allowed_for_current_user: true,
          models: [{ id: "hidden-model", label: "Hidden", available: true }],
        },
        {
          id: "visible-provider", label: "Visible Cloud", enabled: true,
          chat_enabled: true, configured: true, healthy: true,
          health: { status: "healthy" }, allowed_for_current_user: true,
          models: [
            { id: "admin-hidden", label: "Admin hidden", available: true, chat_enabled: false },
            { id: "live-model", label: "Live", available: true, chat_enabled: true },
          ],
        },
      ],
    });
    const changed = vi.fn();
    render(<KarenComposerRuntimeCatalog selection={null} onSelectionChange={changed} />);
    openModels();
    const live = await screen.findByRole("button", { name: "Live (Visible Cloud)" });
    expect(screen.queryByRole("button", { name: /Hidden Cloud|Admin hidden/ })).toBeNull();
    fireEvent.click(live);
    expect(changed).toHaveBeenLastCalledWith({ provider: "visible-provider", model: "live-model" });
  });

  it("keeps identical model IDs distinct by provider and indicates the requested pair", async () => {
    const other = { ...inventory.providers[0], id: "other-provider", label: "Other provider" };
    api.getRuntimeProviderCatalog.mockResolvedValueOnce({ ...inventory, providers: [inventory.providers[0], other] });
    const change = vi.fn();
    render(<KarenComposerRuntimeCatalog selection={{ provider: "other-provider", model: "model-one" }} onSelectionChange={change} />);
    openModels();
    const first = await screen.findByRole("button", { name: "Model one (Local provider)" });
    const second = screen.getByRole("button", { name: "Model one (Other provider)" });
    expect(first.getAttribute("aria-pressed")).toBe("false");
    expect(second.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(first);
    expect(change).toHaveBeenLastCalledWith({ provider: "local-provider", model: "model-one" });
  });

  it("keeps catalog revalidation alive across closing the menu and defers request mutation while busy", async () => {
    const change = vi.fn();
    let resolveRefresh!: (value: typeof inventory) => void;
    api.getRuntimeProviderCatalog.mockResolvedValueOnce(inventory).mockImplementationOnce(
      () => new Promise<typeof inventory>(resolve => { resolveRefresh = resolve; }),
    );
    const selection = { provider: "local-provider", model: "model-one" };
    const view = render(<KarenComposerRuntimeCatalog selection={selection} onSelectionChange={change} />);
    openModels();
    await screen.findByRole("button", { name: "Model one (Local provider)" });
    fireEvent.click(screen.getByRole("button", { name: "Refresh models" }));
    await waitFor(() => expect(api.getRuntimeProviderCatalog).toHaveBeenCalledTimes(2));
    openModels(); // close the disclosure, but leave the catalog owner mounted
    expect(screen.queryByTestId("karen-composer-model-menu")).toBeNull();
    view.rerender(<KarenComposerRuntimeCatalog selection={selection} onSelectionChange={change} disabled />);
    resolveRefresh({ ...inventory, providers: [] });
    await waitFor(() => expect(screen.getByRole("button", { name: /^Model settings:/ })).toBeTruthy());
    openModels();
    await screen.findByText(/No selectable models are verified/);
    expect((screen.getByRole("button", { name: "Automatic routing (Karen default)" }) as HTMLButtonElement).closest("fieldset")?.disabled).toBe(true);
    expect(change).not.toHaveBeenCalled();
    view.rerender(<KarenComposerRuntimeCatalog selection={selection} onSelectionChange={change} />);
    await waitFor(() => expect(change).toHaveBeenCalledWith(null));
  });
});
