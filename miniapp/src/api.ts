import { activeResponse, meetingsResponse, object, preferencesResponse } from "./api-validation";
import type { SigningChallenge } from "./crypto";

type MeetingResponse = ReturnType<typeof meetingsResponse>;
export type Meeting = MeetingResponse["meetings"][number];
export type ActiveStatus = ReturnType<typeof activeResponse>;
export type MeetingPreferences = ReturnType<typeof preferencesResponse>;

export interface CalendarStatus {
  connected: boolean;
  checked_at?: string | null;
  checked_from?: string;
  checked_until?: string;
  configured?: boolean;
  blocked_slots?: number;
  busy_intervals?: [string, string][];
  reserved_intervals?: [string, string][];
  complete?: boolean;
}

export interface SummarySettings {
  summary_enabled: boolean;
  summary_hour: number;
}

export interface AdminSettings extends SummarySettings {
  summary_timezone: string;
  grafana_url: string | null;
  grafana_auth_proxy?: boolean;
  caila?: { model: string; available: string[] } | null;
}

export type Availability = "up" | "down" | "disabled";

export interface ContainerStatus {
  name: string;
  service: string;
  state: "created" | "running" | "paused" | "restarting" | "exited" | "dead" | "removing" | "unknown";
  health: "healthy" | "unhealthy" | "starting" | null;
  completed: boolean;
  reason?: string;
}

export interface SystemIncident {
  started_at: string;
  active: boolean;
  events: { service: string; check: string }[];
  state: "pending" | "ready" | "unavailable" | "disabled";
  diagnosis?: { summary: string; likely_cause: string; next_steps: string[] };
}

export interface SystemStatus {
  server_version?: string;
  checked_at: string;
  services: Record<"telegram" | "postgres" | "redis", Availability> & { caila?: Availability };
  incident?: SystemIncident | null;
  containers: { source?: "kubernetes" } & (
    | { state: "available"; checked_at: string; items: ContainerStatus[] }
    | { state: "disabled" | "unavailable" }
  );
}

export type AccessRole = "user" | "admin";

type Subscription =
  | { included: true }
  | { included: false; active: boolean; expires_at: string | null; price: number };

export interface DirectoryUser {
  user_id: number;
  name: string | null;
  username: string | null;
}

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly reason: string,
  ) {
    super(`API ${status}: ${reason}`);
  }
}

export type Fetch = (input: string, init?: RequestInit) => Promise<Response>;

export class ApiClient {
  constructor(
    private readonly base: string,
    private readonly initData: string,
    private readonly fetchImpl: Fetch,
  ) {}

  private send(path: string, init: RequestInit): Promise<Response> {
    return this.fetchImpl(`${this.base}${path}`, {
      ...init,
      headers: {
        "Content-Type": "application/json",
        Authorization: `tma ${this.initData}`,
        ...(init.headers ?? {}),
      },
    });
  }

  private async response(path: string, init: RequestInit): Promise<unknown> {
    const response = await this.send(path, init);
    const json: unknown = await response.json().catch(() => null);
    const body = object(json) ? json : null;
    if (!response.ok) throw new ApiError(response.status, String(body?.error ?? response.statusText));
    return body;
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const body = await this.response(path, init);
    if (body === null) throw new TypeError("Invalid Envoy API response");
    return body as T;
  }

  grafanaLogin(): Promise<{ url: string }> {
    return this.request("/miniapp/admin/grafana/login", { method: "POST", cache: "no-store" });
  }

  async meetings(): Promise<MeetingResponse> {
    return meetingsResponse(await this.response("/miniapp/meetings", { cache: "no-store" }));
  }

  cancelMeeting(id: string): Promise<{ canceled: boolean }> {
    return this.request(`/miniapp/meetings/${encodeURIComponent(id)}`, { method: "DELETE" });
  }

  setMeetingReminder(id: string, enabled: boolean): Promise<{ reminder: string | null }> {
    return this.request(`/miniapp/meetings/${encodeURIComponent(id)}/reminder`, {
      method: "PATCH", body: JSON.stringify({ enabled }),
    });
  }

  async meetingPreferences(): Promise<MeetingPreferences> {
    return preferencesResponse(await this.response("/miniapp/meeting-preferences", { cache: "no-store" }));
  }

  async updateMeetingPreferences(changes: Partial<MeetingPreferences>): Promise<MeetingPreferences> {
    return preferencesResponse(await this.response("/miniapp/meeting-preferences", {
      method: "PATCH", body: JSON.stringify(changes), keepalive: true,
    }));
  }

  adminSettings(): Promise<AdminSettings> {
    return this.request("/miniapp/admin/settings", { cache: "no-store" });
  }

  async checkAdmin(): Promise<void> {
    const response = await this.send("/miniapp/admin/status", { method: "HEAD", cache: "no-store" });
    if (!response.ok) throw new ApiError(response.status, response.statusText);
  }

  systemStatus(): Promise<SystemStatus> {
    return this.request("/miniapp/admin/status", { cache: "no-store" });
  }

  adminUsers(granted: boolean, query: string, after: number, role: AccessRole): Promise<{ users: DirectoryUser[]; more: boolean }> {
    const flag = role === "user" ? "granted" : "admins";
    const params = new URLSearchParams({ [flag]: granted ? "1" : "0", q: query, after: String(after) });
    return this.request(`/miniapp/admin/${role === "user" ? "members" : "users"}?${params}`);
  }

  invite(username: string, role: AccessRole): Promise<{ command: string }> {
    return this.request(role === "user" ? "/miniapp/admin/member-invites" : "/miniapp/admin/invites", {
      method: "POST", body: JSON.stringify({ username }),
    });
  }

  resetInvites(): Promise<{ reset: boolean }> {
    return this.request("/miniapp/admin/invites", { method: "DELETE" });
  }

  setAccess(userId: number, enabled: boolean, role: AccessRole): Promise<unknown> {
    return this.request(`/miniapp/admin/${role === "user" ? "members" : "users"}/${userId}`, { method: enabled ? "PUT" : "DELETE" });
  }

  updateAdminSettings(changes: Partial<SummarySettings>): Promise<AdminSettings> {
    return this.request("/miniapp/admin/settings", { method: "PATCH", body: JSON.stringify(changes) });
  }

  updateCailaModel(model: string): Promise<{ model: string }> {
    return this.request("/miniapp/admin/settings/model", {
      method: "PATCH", body: JSON.stringify({ model }),
    });
  }

  calendar(): Promise<CalendarStatus> {
    return this.request("/miniapp/profile/calendar", { cache: "no-store" });
  }

  syncCalendar(): Promise<CalendarStatus> {
    return this.request("/miniapp/profile/calendar/sync", { method: "POST" });
  }

  subscription(): Promise<Subscription> {
    return this.request("/miniapp/profile/subscription", { cache: "no-store" });
  }

  paySubscription(): Promise<Subscription> {
    return this.request("/miniapp/profile/subscription", { method: "POST" });
  }

  connectCalendar(url: string, login: string, password: string): Promise<{ connected: boolean }> {
    return this.request("/miniapp/profile/calendar", {
      method: "PUT",
      body: JSON.stringify({ url, login, password }),
    });
  }

  setCalendarEnabled(enabled: boolean): Promise<CalendarStatus> {
    return this.request("/miniapp/profile/calendar", {
      method: "PATCH", body: JSON.stringify({ enabled }),
    });
  }

  disconnectCalendar(): Promise<{ connected: boolean }> {
    return this.request("/miniapp/profile/calendar", { method: "DELETE" });
  }

  schema(): Promise<Record<string, unknown>> {
    return this.request("/miniapp/mandates/schema");
  }

  async active(): Promise<ActiveStatus> {
    return activeResponse(await this.response("/miniapp/mandates/active", { cache: "no-store" }));
  }

  publishMandate(body: Record<string, unknown>, expectedMandateId: string | null): Promise<{ mandate_id: string }> {
    return this.request("/miniapp/mandates/publish", {
      method: "POST",
      body: JSON.stringify({ body, expected_mandate_id: expectedMandateId }),
    });
  }

  challenge(purpose: SigningChallenge["purpose"], params: Record<string, unknown>): Promise<SigningChallenge> {
    return this.request("/miniapp/challenges", {
      method: "POST",
      body: JSON.stringify({ purpose, params }),
    });
  }

  confirm(id: string, signature: string): Promise<Record<string, unknown>> {
    return this.request(`/miniapp/challenges/${encodeURIComponent(id)}/signature`, {
      method: "POST",
      body: JSON.stringify({ signature }),
    });
  }
}
