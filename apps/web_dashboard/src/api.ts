const API_BASE = "/api/v1";

export class ApiClient {
  private token: string | null = localStorage.getItem("forex_access_token");

  setToken(token: string | null) {
    this.token = token;
    if (token) {
      localStorage.setItem("forex_access_token", token);
    } else {
      localStorage.removeItem("forex_access_token");
    }
  }

  getToken(): string | null {
    return this.token;
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const headers = new Headers(init.headers ?? {});
    headers.set("Content-Type", "application/json");
    if (this.token) {
      headers.set("Authorization", `Bearer ${this.token}`);
    }
    const resp = await fetch(`${API_BASE}${path}`, { ...init, headers });
    if (!resp.ok) {
      const detail = await resp.text();
      throw new Error(`${resp.status}: ${detail}`);
    }
    return (await resp.json()) as T;
  }

  login(username: string, password: string) {
    return this.request<{ access_token: string; refresh_token: string }>("/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password })
    });
  }

  meta() {
    return this.request<import("./types").MetaInfo>("/meta");
  }

  accounts() {
    return this.request<import("./types").Account[]>("/accounts");
  }

  positions(status?: string) {
    const qs = status ? `?status=${encodeURIComponent(status)}` : "";
    return this.request<import("./types").Position[]>(`/positions${qs}`);
  }

  candles(pair: string, tf: string) {
    return this.request<import("./types").CandlePoint[]>(
      `/candles?pair=${encodeURIComponent(pair)}&tf=${encodeURIComponent(tf)}&limit=200`
    );
  }

  cycles() {
    return this.request<import("./types").CycleSummary[]>("/cycles");
  }

  cycleDetail(runId: string) {
    return this.request<import("./types").CycleDetail>(`/cycles/${encodeURIComponent(runId)}`);
  }

  reviews() {
    return this.request<import("./types").PerformanceReview[]>("/reviews");
  }

  proposals() {
    return this.request<import("./types").ImprovementProposal[]>("/proposals");
  }

  approveProposal(id: string) {
    return this.request<unknown>(`/proposals/${encodeURIComponent(id)}/approve`, {
      method: "POST"
    });
  }

  rejectProposal(id: string) {
    return this.request<unknown>(`/proposals/${encodeURIComponent(id)}/reject`, {
      method: "POST"
    });
  }

  activeConfig() {
    return this.request<import("./types").ConfigVersion>("/config/active");
  }

  configVersions() {
    return this.request<import("./types").ConfigVersion[]>("/config/versions");
  }

  rollbackConfig(versionId: string) {
    return this.request<unknown>(`/config/rollback/${encodeURIComponent(versionId)}`, {
      method: "POST"
    });
  }

  pause(reason: string) {
    return this.request<unknown>("/system/pause", {
      method: "POST",
      body: JSON.stringify({ reason, flatten: false })
    });
  }

  resume(reason: string) {
    return this.request<unknown>("/system/resume", {
      method: "POST",
      body: JSON.stringify({ reason, flatten: false })
    });
  }

  killSwitch(reason: string) {
    return this.request<unknown>("/system/kill-switch", {
      method: "POST",
      headers: { "X-Confirm-Kill-Switch": "CONFIRM" },
      body: JSON.stringify({ reason, flatten: true })
    });
  }
}

export const api = new ApiClient();
