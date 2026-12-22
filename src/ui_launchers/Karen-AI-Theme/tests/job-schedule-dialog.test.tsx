import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), current: true }));
vi.mock("@/lib/api", () => ({
  apiClient: { get: api.get, post: api.post },
  isCurrentApiPrincipalScope: () => api.current,
}));
import { JobScheduleDialog } from "@/components/automation/JobScheduleDialog";

const scope = { tenant_id: "tenant", user_id: "user", revision: 1 };
beforeEach(() => {
  vi.clearAllMocks();
  api.current = true;
  api.get.mockResolvedValue([]);
});
afterEach(cleanup);

it("creates an explicit daily job schedule with timezone", async () => {
  api.post.mockResolvedValue({ id: "cron1", type: "Job", targetId: "job1", schedule: "30 7 * * *", timezone_id: "America/Detroit", enabled: true, nextRun: "tomorrow" });
  render(<JobScheduleDialog job={{ id: "job1", name: "Briefing" }} scope={scope} onClose={() => {}} />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  fireEvent.change(screen.getByLabelText("Daily time"), { target: { value: "07:30" } });
  fireEvent.change(screen.getByLabelText("IANA timezone"), { target: { value: "America/Detroit" } });
  const save = screen.getByRole("button", { name: "Create daily schedule" });
  await waitFor(() => expect((save as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(save);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/automation/cron", {
    taskName: "Briefing", schedule: "30 7 * * *", timezone_id: "America/Detroit",
    type: "Job", targetId: "job1", enabled: true, action: "execute",
  }, {}, scope));
  expect(await screen.findByText(/Schedule created/)).toBeTruthy();
});

it("blocks another submission when the result is uncertain", async () => {
  api.post.mockRejectedValue(new Error("timeout"));
  render(<JobScheduleDialog job={{ id: "job1", name: "Briefing" }} scope={scope} onClose={() => {}} />);
  fireEvent.change(screen.getByLabelText("IANA timezone"), { target: { value: "UTC" } });
  const save = screen.getByRole("button", { name: "Create daily schedule" }) as HTMLButtonElement;
  await waitFor(() => expect(save.disabled).toBe(false));
  fireEvent.click(save);
  expect(await screen.findByText(/could not be confirmed/)).toBeTruthy();
  expect(save.disabled).toBe(true);
});
