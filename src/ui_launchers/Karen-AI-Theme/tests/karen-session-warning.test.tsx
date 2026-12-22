import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ check: vi.fn(), refresh: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiClient: { checkSessionStatus: mocks.check } }));
vi.mock("@/lib/auth", () => ({ authService: { refreshToken: mocks.refresh } }));

import SessionWarning from "@/components/SessionWarning";

beforeEach(() => {
  mocks.check.mockReset().mockResolvedValue({
    isValid: true, shouldShowWarning: true, timeUntilExpiry: 500,
  });
  mocks.refresh.mockReset().mockResolvedValue("rotated");
});
afterEach(cleanup);

it("renews a near-expiry session without requiring a click", async () => {
  render(<SessionWarning />);
  await waitFor(() => expect(mocks.refresh).toHaveBeenCalledTimes(1));
  expect(screen.queryByRole("button", { name: "Retry renewal" })).toBeNull();
});

it("offers recovery when coordinated renewal fails", async () => {
  mocks.refresh.mockRejectedValueOnce(new Error("Unavailable"));
  render(<SessionWarning />);
  const retry = await screen.findByRole("button", { name: "Retry renewal" });
  fireEvent.click(retry);
  await waitFor(() => expect(screen.queryByRole("button", { name: "Retry renewal" })).toBeNull());
  expect(mocks.refresh).toHaveBeenCalledTimes(2);
});
