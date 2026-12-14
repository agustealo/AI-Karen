import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import OptimizationSettings from "@/components/settings/OptimizationSettings";

const api = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
}));

const toastMock = vi.hoisted(() => vi.fn());

vi.mock("@/lib/api", () => ({ apiClient: api }));
vi.mock("@/hooks/use-toast", () => ({ useToast: () => ({ toast: toastMock }) }));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("KAPI-01B.3G OptimizationSettings canonical contract", () => {
  it("reads and saves only canonical /api/performance/optimization/* routes without calling /api/optimization/config", async () => {
    api.get.mockImplementation(async (path: string) => {
      if (path === "/api/performance/optimization/config") {
        return {
          configuration: {
            enable_performance_optimization: true,
            deployment_mode: "development",
            max_worker_threads: 4,
            cpu_threshold: 80,
            memory_threshold: 85,
            enable_performance_monitoring: true,
          },
        };
      }
      if (path === "/api/performance/optimization/status") {
        return {
          optimization_enabled: true,
          deployment_mode: "development",
          components: { performance_config: true, performance_monitoring: true },
        };
      }
      throw new Error(`Unexpected GET ${path}`);
    });
    api.post.mockResolvedValue({ success: true });

    render(<OptimizationSettings />);

    await waitFor(() => {
      expect(api.get).toHaveBeenCalledWith("/api/performance/optimization/config");
      expect(api.get).toHaveBeenCalledWith("/api/performance/optimization/status");
    });
    expect(api.get).not.toHaveBeenCalledWith("/api/optimization/config");

    const saveBtn = await screen.findByRole("button", { name: /save settings/i });
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        "/api/performance/optimization/config",
        expect.objectContaining({
          enable_performance_optimization: true,
          deployment_mode: "development",
          max_worker_threads: 4,
        }),
      );
    });
    expect(api.post).not.toHaveBeenCalledWith("/api/optimization/config", expect.anything());
  });
});
