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

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isNonemptyString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every(isNonemptyString);
}

function parseFirstAdminResponse(payload: unknown): FirstAdminResponse {
  if (!isRecord(payload)) {
    throw new Error("Invalid owner creation response.");
  }
  const user = payload.user;
  if (
    !isNonemptyString(payload.access_token) ||
    !isNonemptyString(payload.refresh_token) ||
    payload.token_type !== "bearer" ||
    typeof payload.expires_in !== "number" ||
    !Number.isSafeInteger(payload.expires_in) ||
    payload.expires_in <= 0 ||
    !isRecord(user) ||
    !isNonemptyString(user.user_id) ||
    !isNonemptyString(user.tenant_id) ||
    !isNonemptyString(user.email) ||
    !isNonemptyString(user.full_name) ||
    user.is_active !== true ||
    !isStringArray(user.roles) ||
    !user.roles.includes("admin") ||
    !isRecord(user.preferences) ||
    !isStringArray(payload.permissions) ||
    !isNonemptyString(payload.message)
  ) {
    throw new Error("Invalid owner creation response.");
  }
  // Shape validation only; the backend still owns session authentication.
  return {
    access_token: payload.access_token,
    refresh_token: payload.refresh_token,
    token_type: payload.token_type,
    expires_in: payload.expires_in,
    user,
    permissions: payload.permissions,
    message: payload.message,
  };
}

class SetupService {
  private readonly timeoutMs = 10000;

  private async request<T>(
    input: RequestInfo | URL,
    read: (response: Response) => Promise<T>,
    init?: RequestInit,
  ): Promise<T> {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), this.timeoutMs);

    try {
      const response = await fetch(input, {
        ...init,
        credentials: "include",
        cache: "no-store",
        signal: controller.signal,
      });
      // Fetch resolves at headers, not at the end of the response body.
      // Keep the same deadline active while consuming the body.
      const result = await read(response);
      if (controller.signal.aborted) {
        throw new Error("Setup request timed out.");
      }
      return result;
    } catch (error) {
      if (controller.signal.aborted) {
        throw new Error("Setup request timed out.");
      }
      throw error;
    } finally {
      window.clearTimeout(timeout);
    }
  }

  async getFirstRunStatus(): Promise<FirstRunStatus> {
    return this.request("/api/auth/first-run", async (response) => {
      if (!response.ok) {
        throw new Error(`Setup status unavailable (${response.status})`);
      }
      const payload: unknown = await response.json();
      if (
        !payload ||
        typeof payload !== "object" ||
        Array.isArray(payload) ||
        !("first_run_required" in payload) ||
        typeof payload.first_run_required !== "boolean" ||
        !("message" in payload) ||
        typeof payload.message !== "string"
      ) {
        throw new Error("Invalid setup status response.");
      }
      return {
        first_run_required: payload.first_run_required,
        message: payload.message,
      };
    });
  }

  async getSystemReadiness(): Promise<SystemReadiness> {
    try {
      const [backendReady, authReady] = await Promise.all([
        this.request("/api/health", async (response) => {
          if (!response.ok) return false;
          try {
            const health: unknown = await response.json();
            return (
              typeof health === "object" &&
              health !== null &&
              !Array.isArray(health) &&
              (health as Record<string, unknown>).status === "ok" &&
              (health as Record<string, unknown>).backend_ready === true
            );
          } catch {
            return false;
          }
        }),
        this.request("/api/auth/health", async (response) => response.ok),
      ]);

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
    const payload = await this.request<FirstAdminResponse>(
      "/api/auth/first-run/setup",
      async (response) => {
        if (!response.ok) {
          throw new Error(await this.readErrorMessage(response));
        }
        if (response.status !== 201) {
          throw new Error("Invalid owner creation response.");
        }
        return parseFirstAdminResponse(await response.json());
      },
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(input),
      },
    );

    const confirmedStatus = await this.getFirstRunStatus();
    if (confirmedStatus.first_run_required) {
      throw new Error(
        "The backend has not confirmed setup completion. Check the installation state before trying again.",
      );
    }

    this.adoptAuthenticatedSetup(payload);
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
