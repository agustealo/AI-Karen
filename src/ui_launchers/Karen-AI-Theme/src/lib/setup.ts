"use client";

export type SetupState = "checking" | "required" | "configured" | "blocked";

export interface FirstRunStatus {
  first_run_required: boolean;
  message: string;
}

export interface SystemReadiness {
  api: "ready" | "error";
  auth: "ready" | "error";
  database: "ready" | "degraded" | "unknown";
  message?: string;
}

export interface FirstAdminInput {
  email: string;
  full_name: string;
  password: string;
  confirm_password: string;
}

export interface FirstAdminResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
  user: Record<string, unknown>;
  permissions: string[];
  message: string;
}

class SetupService {
  private readonly timeoutMs = 10000;

  private async request(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), this.timeoutMs);

    try {
      return await fetch(input, {
        ...init,
        credentials: "include",
        cache: "no-store",
        signal: controller.signal,
      });
    } finally {
      window.clearTimeout(timeout);
    }
  }

  async getFirstRunStatus(): Promise<FirstRunStatus> {
    const response = await this.request("/api/auth/first-run");
    if (!response.ok) {
      throw new Error(`Setup status unavailable (${response.status})`);
    }
    return response.json();
  }

  async getSystemReadiness(): Promise<SystemReadiness> {
    try {
      const [healthResponse, authResponse] = await Promise.all([
        this.request("/api/health"),
        this.request("/api/auth/health"),
      ]);

      let backendReady = false;
      if (healthResponse.ok) {
        try {
          const health: unknown = await healthResponse.json();
          backendReady =
            typeof health === "object" &&
            health !== null &&
            !Array.isArray(health) &&
            (health as Record<string, unknown>).status === "ok" &&
            (health as Record<string, unknown>).backend_ready === true;
        } catch {
          backendReady = false;
        }
      }

      const authReady = authResponse.ok;

      if (!backendReady || !authReady) {
        return {
          api: backendReady ? "ready" : "error",
          auth: authReady ? "ready" : "error",
          database: backendReady ? "ready" : "unknown",
          message: "One or more required services are unavailable.",
        };
      }

      return {
        api: "ready",
        auth: "ready",
        database: "ready",
      };
    } catch (error) {
      return {
        api: "error",
        auth: "error",
        database: "unknown",
        message: error instanceof Error ? error.message : "System readiness check failed.",
      };
    }
  }

  async createFirstAdmin(input: FirstAdminInput): Promise<FirstAdminResponse> {
    const response = await this.request("/api/auth/first-run/setup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    });

    if (!response.ok) {
      throw new Error(await this.readErrorMessage(response));
    }

    const payload: FirstAdminResponse = await response.json();
    this.adoptAuthenticatedSetup(payload);

    const confirmedStatus = await this.getFirstRunStatus();
    if (confirmedStatus.first_run_required) {
      throw new Error(
        "The owner was created, but the backend has not confirmed setup completion. Check the installation state and try again.",
      );
    }

    return payload;
  }

  private async readErrorMessage(response: Response): Promise<string> {
    const fallback = `Unable to create the first administrator (${response.status}).`;

    try {
      const payload = await response.json();
      if (typeof payload?.detail === "string" && payload.detail.trim()) {
        return payload.detail;
      }
      if (typeof payload?.message === "string" && payload.message.trim()) {
        return payload.message;
      }
      if (Array.isArray(payload?.detail)) {
        const details = payload.detail
          .map((item: unknown) =>
            typeof item === "object" && item !== null && "msg" in item
              ? String((item as { msg: unknown }).msg)
              : "",
          )
          .filter(Boolean);
        if (details.length > 0) {
          return details.join(" ");
        }
      }
    } catch {
      // Keep the safe fallback for non-JSON failures.
    }

    return fallback;
  }

  private adoptAuthenticatedSetup(payload: FirstAdminResponse): void {
    try {
      localStorage.setItem("access_token", payload.access_token);
      localStorage.setItem("refresh_token", payload.refresh_token);
      localStorage.setItem("user_data", JSON.stringify(payload.user));
      localStorage.setItem("kari_session_expected", "true");
      localStorage.setItem("kari_login_success_at", String(Date.now()));
    } catch {
      // The backend-owned HttpOnly cookie remains the session authority.
    }
  }
}

export const setupService = new SetupService();
