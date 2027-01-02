import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  get: vi.fn(), post: vi.fn(), put: vi.fn(), toast: vi.fn(),
  user: { tenant_id: "tenant-a", user_id: "alice", preferences: {} },
}));
vi.mock("@/lib/api", () => ({
  apiClient: { get: mocks.get, post: mocks.post, put: mocks.put },
  captureApiPrincipalScope: (tenant_id: string, user_id: string) => ({ tenant_id, user_id, revision: 1 }),
  isCurrentApiPrincipalScope: (scope: { tenant_id: string; user_id: string }) =>
    scope.tenant_id === mocks.user.tenant_id && scope.user_id === mocks.user.user_id,
  ApiError: class ApiError extends Error {
    status: number;
    constructor(status: number, message: string) {
      super(message);
      this.status = status;
    }
  },
}));
vi.mock("@/lib/useAuth", () => ({ useAuth: () => ({ user: mocks.user }) }));
vi.mock("@/lib/auth", () => ({ authService: { updateCurrentUser: vi.fn() } }));
vi.mock("@/hooks/use-toast", () => ({ useToast: () => ({ toast: mocks.toast }) }));

import { ApiError } from "@/lib/api";
import PersonaSettings from "@/components/settings/PersonaSettings";

const observed = "2027-01-01T11:00:00.123456";
const committed = "2027-01-01T11:00:00.123457";
const other = "2027-01-01T11:00:00.123458";
const record = {
  id: "troy", name: "Troy", description: "Design collaborator",
  system_prompt: "Original saved instructions", updated_at: observed, is_system_persona: false, is_active: true,
};
const originalPrefs = { revision: 7, active_persona_id: "troy", show_persona_selector: true };
const scope = { tenant_id: "tenant-a", user_id: "alice", revision: 1 };
const editor = () => screen.getByRole("textbox", { name: "Core Instructions Editor" }) as HTMLTextAreaElement;
const save = () => screen.getByRole("button", { name: "Save Instructions" }) as HTMLButtonElement;

function responses(version = observed, text = record.system_prompt) {
  mocks.get.mockImplementation((path: string) => {
    expect(path).toBe("/api/personas/preferences/me?include_personas=true");
    return Promise.resolve({
      ...originalPrefs, user_id: mocks.user.user_id, tenant_id: mocks.user.tenant_id,
      available_personas: [{ ...record, updated_at: version, system_prompt: text }],
    });
  });
}

beforeEach(() => {
  window.sessionStorage.clear();
  mocks.user = { tenant_id: "tenant-a", user_id: "alice", preferences: {} };
  mocks.get.mockReset();
  mocks.post.mockReset();
  mocks.put.mockReset();
  mocks.toast.mockClear();
  responses();
});
afterEach(() => cleanup());

async function mount() {
  const view = render(<PersonaSettings />);
  await waitFor(() => expect(editor().disabled).toBe(false));
  return view;
}

describe("Persona editor definition revision integrity", () => {
  it("preserves the exact observed token and uses the committed token on a second edit", async () => {
    mocks.post.mockResolvedValueOnce({ revision: 8, active_persona_id: "troy", definition_updated_at: committed })
      .mockResolvedValueOnce({ revision: 9, active_persona_id: "troy", definition_updated_at: other });
    await mount();
    expect(editor().value).toBe(record.system_prompt);
    fireEvent.change(editor(), { target: { value: "First edited instructions" } });
    fireEvent.click(save());
    await waitFor(() => expect(mocks.post).toHaveBeenCalledWith(
      "/api/personas/troy/save-and-activate",
      { name: record.name, description: record.description, system_prompt: "First edited instructions",
        expected_revision: 7, expected_definition_updated_at: observed }, {}, scope,
    ));
    await waitFor(() => expect(save().disabled).toBe(false));
    fireEvent.change(editor(), { target: { value: "Second edited instructions" } });
    fireEvent.click(save());
    await waitFor(() => expect(mocks.post).toHaveBeenLastCalledWith(
      "/api/personas/troy/save-and-activate",
      { name: record.name, description: record.description, system_prompt: "Second edited instructions",
        expected_revision: 8, expected_definition_updated_at: committed }, {}, scope,
    ));
    expect(mocks.get).toHaveBeenCalledTimes(1);
  });

  it("blocks an older draft after conflict and reload until the user explicitly discards it", async () => {
    mocks.post.mockRejectedValueOnce(new ApiError(409, "definition revision conflict"));
    const view = await mount();
    fireEvent.change(editor(), { target: { value: "Unsaved private draft" } });
    fireEvent.click(save());
    await waitFor(() => expect(screen.getByRole("alert")).toBeTruthy());
    expect(editor().value).toBe("Unsaved private draft");
    expect(save().disabled).toBe(true);
    view.unmount();
    responses(other, "Newer saved instructions");
    await mount();
    expect(editor().value).toBe("Unsaved private draft");
    expect(save().disabled).toBe(true);
    expect(mocks.post).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Discard draft and load latest" }));
    await waitFor(() => expect(editor().value).toBe("Newer saved instructions"));
    await waitFor(() => expect(save().disabled).toBe(false));
    mocks.post.mockResolvedValueOnce({ revision: 8, active_persona_id: "troy",
      definition_updated_at: "2027-01-01T11:00:00.123459" });
    fireEvent.change(editor(), { target: { value: "Reviewed newer instructions" } });
    fireEvent.click(save());
    await waitFor(() => expect(mocks.post).toHaveBeenLastCalledWith(
      "/api/personas/troy/save-and-activate",
      expect.objectContaining({ expected_definition_updated_at: other }), {}, scope,
    ));
  });

  it("restores only the same principal's draft and preserves its original version", async () => {
    const view = await mount();
    fireEvent.change(editor(), { target: { value: "Alice unsaved instructions" } });
    view.unmount();
    const restored = await mount();
    expect(editor().value).toBe("Alice unsaved instructions");
    expect(save().disabled).toBe(false);
    restored.unmount();
    mocks.user = { tenant_id: "tenant-b", user_id: "bob", preferences: {} };
    responses(other, "Bob saved instructions");
    await mount();
    expect(editor().value).toBe("Bob saved instructions");
    expect(mocks.post).not.toHaveBeenCalled();
  });

  it("refuses to save if the backend omits a usable definition version", async () => {
    responses("");
    await mount();
    expect(save().disabled).toBe(true);
    expect(mocks.post).not.toHaveBeenCalled();
  });

  it("rejects short and oversized drafts locally without losing their versions", async () => {
    mocks.post.mockResolvedValueOnce({ revision: 8, active_persona_id: "troy",
      definition_updated_at: committed });
    await mount();
    for (const invalid of ["short", "x".repeat(2001)]) {
      fireEvent.change(editor(), { target: { value: invalid } });
      fireEvent.click(save());
      expect(mocks.post).not.toHaveBeenCalled();
      expect(editor().value).toBe(invalid);
      expect(save().disabled).toBe(false);
    }
    // Pydantic counts Unicode code points, including astral characters once.
    const valid = "🌱".repeat(2000);
    fireEvent.change(editor(), { target: { value: valid } });
    fireEvent.click(save());
    await waitFor(() => expect(mocks.post).toHaveBeenCalledWith(
      "/api/personas/troy/save-and-activate",
      expect.objectContaining({ system_prompt: valid, expected_revision: 7,
        expected_definition_updated_at: observed }), {}, scope,
    ));
  });

  it("retains both observed versions and permits correction after HTTP 422", async () => {
    mocks.post.mockRejectedValueOnce(new ApiError(422, "request validation failed"))
      .mockResolvedValueOnce({ revision: 8, active_persona_id: "troy",
        definition_updated_at: committed });
    await mount();
    fireEvent.change(editor(), { target: { value: "First valid length draft" } });
    fireEvent.click(save());
    await waitFor(() => expect(mocks.toast).toHaveBeenCalledWith(
      expect.objectContaining({ title: "Persona instructions need editing" }),
    ));
    expect(editor().value).toBe("First valid length draft");
    await waitFor(() => expect(save().disabled).toBe(false));
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.change(editor(), { target: { value: "Corrected instructions" } });
    fireEvent.click(save());
    await waitFor(() => expect(mocks.post).toHaveBeenLastCalledWith(
      "/api/personas/troy/save-and-activate",
      expect.objectContaining({ system_prompt: "Corrected instructions", expected_revision: 7,
        expected_definition_updated_at: observed }), {}, scope,
    ));
  });

  it("does not accept a missing committed definition version as a successful receipt", async () => {
    mocks.post.mockResolvedValueOnce({ revision: 8, active_persona_id: "troy" });
    await mount();
    fireEvent.change(editor(), { target: { value: "Still unconfirmed instructions" } });
    fireEvent.click(save());
    await waitFor(() => expect(screen.getByRole("alert")).toBeTruthy());
    expect(editor().value).toBe("Still unconfirmed instructions");
    expect(save().disabled).toBe(true);
    expect(mocks.toast).not.toHaveBeenCalledWith(expect.objectContaining({ title: "Persona Instructions Saved" }));
  });
});

describe("Persona editor coherent configuration projection", () => {
  it("refuses to edit when the revision arrives without its catalog", async () => {
    mocks.get.mockResolvedValueOnce({
      ...originalPrefs, user_id: "alice", tenant_id: "tenant-a", available_personas: null,
    });
    render(<PersonaSettings />);
    await waitFor(() => expect(mocks.toast).toHaveBeenCalledWith(expect.objectContaining({
      title: "Persona backend unavailable",
    })));
    expect(save().disabled).toBe(true);
    expect(mocks.post).not.toHaveBeenCalled();
    expect(mocks.get).toHaveBeenCalledTimes(1);
  });

  it("rejects a configuration projection attributed to another owner", async () => {
    mocks.get.mockResolvedValueOnce({
      ...originalPrefs, user_id: "bob", tenant_id: "tenant-a", available_personas: [record],
    });
    render(<PersonaSettings />);
    await waitFor(() => expect(mocks.toast).toHaveBeenCalledWith(expect.objectContaining({
      title: "Persona backend unavailable",
    })));
    expect(save().disabled).toBe(true);
    expect(mocks.post).not.toHaveBeenCalled();
  });
});
