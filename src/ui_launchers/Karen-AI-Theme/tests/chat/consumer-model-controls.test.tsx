import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { KarenComposerRuntimeCatalog } from "@/components/chat/KarenComposerRuntimeCatalog";

const api = vi.hoisted(() => ({
  getRuntimeProviderCatalog: vi.fn(),
  get: vi.fn(),
}));
const auth = vi.hoisted(() => ({
  user: null as { tenant_id: string; user_id: string } | null,
  revision: 0,
}));
vi.mock("@/lib/useAuth", () => ({
  useAuth: () => ({ user: auth.user, isAuthenticated: auth.user !== null }),
}));
vi.mock("@/lib/api", () => ({
  apiClient: api,
  captureApiPrincipalScope: (tenant_id: string, user_id: string) =>
    auth.user?.tenant_id === tenant_id && auth.user?.user_id === user_id
      ? { tenant_id, user_id, revision: auth.revision } : null,
  isCurrentApiPrincipalScope: (scope: { tenant_id: string; user_id: string; revision: number }) =>
    auth.user?.tenant_id === scope.tenant_id && auth.user?.user_id === scope.user_id &&
    auth.revision === scope.revision,
}));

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
  vi.resetAllMocks();
  auth.user = null;
  auth.revision = 0;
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

  it("retires a stale local request through the invalidation callback without overwriting preference", async () => {
    api.getRuntimeProviderCatalog.mockResolvedValueOnce({ ...inventory, providers: [] });
    const change = vi.fn();
    const invalidated = vi.fn();
    render(<KarenComposerRuntimeCatalog
      selection={{ provider: "saved-provider", model: "saved-model" }}
      onSelectionChange={change}
      onSelectionInvalidated={invalidated}
    />);
    await waitFor(() => expect(invalidated).toHaveBeenCalledTimes(1));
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

describe("authenticated personal connection catalog", () => {
  const endpoint = "/api/settings/model/credentials/chat-connections?limit=50";
  const id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
  const next = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
  const other = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
  const row = (credential_id: string, model: string) =>
    ({ scope: "personal", provider: "openai", model, credential_id });
  const page = (connections: ReturnType<typeof row>[], next_cursor: string | null = null) =>
    ({ policy_enabled: true, runtime_authorized: false, connections, next_cursor });
  beforeEach(() => {
    auth.user = { tenant_id: "tenant-a", user_id: "user-a" };
    auth.revision = 1;
  });

  it("loads only on disclosure and forwards the exact explicitly selected connection", async () => {
    const change = vi.fn();
    api.get.mockResolvedValue(page([row(id, "private-model")]));
    render(<KarenComposerRuntimeCatalog selection={null} onSelectionChange={change} />);
    expect(api.get).not.toHaveBeenCalled();
    openModels();
    const choice = await screen.findByRole("button", { name: /private-model.*Personal connection/i });
    expect(api.get).toHaveBeenCalledWith(endpoint, { ...auth.user, revision: 1 });
    expect(change).not.toHaveBeenCalled();
    fireEvent.click(choice);
    expect(change).toHaveBeenCalledExactlyOnceWith({ provider: "openai", model: "private-model", credentialId: id });
  });

  it("starts the new principal on page one and discards the previous principal's late page", async () => {
    let resolveLate!: (value: ReturnType<typeof page>) => void;
    api.get.mockResolvedValueOnce(page([row(id, "first-model")], next))
      .mockImplementationOnce(() => new Promise<ReturnType<typeof page>>(resolve => { resolveLate = resolve; }))
      .mockResolvedValueOnce(page([row(other, "other-model")]));
    const change = vi.fn();
    const view = render(<KarenComposerRuntimeCatalog selection={null} onSelectionChange={change} />);
    openModels();
    await screen.findByRole("button", { name: /first-model.*Personal connection/i });
    fireEvent.click(screen.getByRole("button", { name: "Next connections" }));
    await waitFor(() => expect(api.get).toHaveBeenNthCalledWith(2, endpoint + "&after=" + next,
      { tenant_id: "tenant-a", user_id: "user-a", revision: 1 }));
    auth.user = { tenant_id: "tenant-b", user_id: "user-b" };
    auth.revision = 2;
    view.rerender(<KarenComposerRuntimeCatalog selection={null} onSelectionChange={change} />);
    await screen.findByRole("button", { name: /other-model.*Personal connection/i });
    expect(api.get).toHaveBeenNthCalledWith(3, endpoint, { ...auth.user, revision: 2 });
    await act(async () => { resolveLate(page([row(other, "late-old-model")])); });
    expect(screen.queryByRole("button", { name: /late-old-model|first-model/ })).toBeNull();
    expect(change).not.toHaveBeenCalled();
  });

  it("rejects a page purporting to grant runtime execution", async () => {
    api.get.mockResolvedValue({ ...page([row(id, "forged-model")]), runtime_authorized: true });
    render(<KarenComposerRuntimeCatalog selection={null} onSelectionChange={vi.fn()} />);
    openModels();
    await screen.findByText(/Personal connection catalog unavailable/);
    expect(screen.queryByRole("button", { name: /forged-model/ })).toBeNull();
  });

  it("invalidates a displayed personal page after same-account authentication changes", async () => {
    api.get.mockResolvedValueOnce(page([row(id, "old-login-model")]))
      .mockResolvedValueOnce(page([]));
    const change = vi.fn();
    const view = render(<KarenComposerRuntimeCatalog selection={null} onSelectionChange={change} />);
    openModels();
    await screen.findByRole("button", { name: /old-login-model/ });
    auth.revision = 2;
    view.rerender(<KarenComposerRuntimeCatalog selection={null} onSelectionChange={change} />);
    await screen.findByText("No eligible connections on this page.");
    expect(api.get).toHaveBeenNthCalledWith(2, endpoint, { ...auth.user, revision: 2 });
    expect(screen.queryByRole("button", { name: /old-login-model/ })).toBeNull();
    expect(change).not.toHaveBeenCalled();
  });
});

describe("personal connection workspace compatibility", () => {
  it("does not fetch or offer personal choices in an Agent Runtime workspace", async () => {
    auth.user = { tenant_id: "tenant-a", user_id: "user-a" };
    auth.revision = 1;
    const change = vi.fn();
    render(<KarenComposerRuntimeCatalog selection={null} onSelectionChange={change} personalConnectionsAllowed={false} />);
    openModels();
    await screen.findByRole("button", { name: "Model one (Local provider)" });
    expect(screen.getByText(/Personal connections are unavailable in an Agent Runtime workspace/)).toBeTruthy();
    expect(api.get).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Model one (Local provider)" }));
    expect(change).toHaveBeenCalledExactlyOnceWith({ provider: "local-provider", model: "model-one" });
  });

  it("withdraws personal choices and ignores pending discovery when a workspace is attached", async () => {
    auth.user = { tenant_id: "tenant-a", user_id: "user-a" };
    auth.revision = 1;
    let resolvePage!: (value: unknown) => void;
    api.get.mockImplementationOnce(() => new Promise(resolve => { resolvePage = resolve; }));
    const change = vi.fn();
    const view = render(<KarenComposerRuntimeCatalog selection={null} onSelectionChange={change} />);
    openModels();
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
    view.rerender(<KarenComposerRuntimeCatalog selection={null} onSelectionChange={change} personalConnectionsAllowed={false} />);
    await act(async () => { resolvePage({ policy_enabled: true, runtime_authorized: false, next_cursor: null,
      connections: [{ scope: "personal", provider: "openai", model: "late-private-model",
        credential_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa" }] }); });
    expect(screen.queryByRole("button", { name: /late-private-model/ })).toBeNull();
    expect(screen.getByRole("button", { name: "Automatic routing (Karen default)" })).toBeTruthy();
    expect(change).not.toHaveBeenCalled();
  });
});
