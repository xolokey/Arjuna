import type {
  Health, Incident, IncidentSummary, Notification, Offer, PaxImpact, Task, Traveller, WorkOrder,
} from "./types";

const BASE = import.meta.env.VITE_API_URL ?? "/api";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(BASE + path, {
      ...init,
      headers: { "content-type": "application/json", ...(init?.headers ?? {}) },
    });
  } catch {
    throw new ApiError(0, "Cannot reach the backend. Is it running on port 8000?");
  }
  if (res.status === 401 && !path.startsWith("/auth/")) {
    window.dispatchEvent(new Event("auth:expired"));   // session ended: AuthProvider sends the user to /login
  }
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const body = await res.json();
      msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch { /* keep statusText */ }
    throw new ApiError(res.status, msg);
  }
  return res.json() as Promise<T>;
}

const post = <T>(path: string, body?: unknown) =>
  req<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

export type DecisionType = "approve" | "override" | "reject" | "request_reanalysis" | "resolve";

export interface User {
  kind: "controller" | "staff" | "technician" | "traveller";
  name: string;
  staff_id?: string | null;
  email?: string | null;
  role?: string | null;
  station?: string | null;
  passenger_id?: string | null;
}

export interface DemoAccounts {
  password: string;
  staff: { email: string; name: string; role: string; station: string | null }[];
  travellers: { booking_ref: string; surname: string; name: string; language: string; route: string }[];
}

export const api = {
  me: () => req<{ user: User | null }>("/auth/me"),
  login: (email: string, password: string) => post<{ user: User }>("/auth/login", { email, password }),
  travellerLogin: (booking_ref: string, surname: string) =>
    post<{ user: User }>("/auth/traveller-login", { booking_ref, surname }),
  logout: () => post<{ ok: boolean }>("/auth/logout"),
  demoAccounts: () => req<DemoAccounts>("/auth/demo-accounts"),

  health: () => req<Health>("/health"),
  scenarios: () => req<{ name: string; description: string }[]>("/scenarios"),
  runScenario: (name: string, speed = 1) => post<unknown>(`/scenarios/${name}/run?speed=${speed}`),
  resetSimulation: () => post<{ reset: boolean; incidents_cleared: number; queued_events_dropped: number }>("/simulation/reset"),
  recentEvents: (limit = 100) => req<import("./types").LiveMessage[]>(`/events/recent?limit=${limit}`),

  incidents: () => req<IncidentSummary[]>("/incidents"),
  incident: (id: string) => req<Incident>(`/incidents/${id}`),
  passengers: (id: string, p: { reason?: string; priority_only?: boolean; version?: number; limit?: number; offset?: number }) => {
    const q = new URLSearchParams();
    Object.entries(p).forEach(([k, v]) => v !== undefined && v !== "" && q.set(k, String(v)));
    return req<{ total: number; items: PaxImpact[] }>(`/incidents/${id}/passengers?${q}`);
  },
  decide: (id: string, body: { type: DecisionType; controller: string; option_id?: string;
                                excluded_action_ids?: string[]; reason?: string }) =>
    post<IncidentSummary>(`/incidents/${id}/decision`, body),
  audit: (id: string) => req<{ at: string; actor: string; action: string; details: Record<string, unknown> }[]>(
    `/incidents/${id}/audit`),
  incidentTasks: (id: string) => req<Task[]>(`/incidents/${id}/tasks`),
  notificationStats: (id: string) => req<{
    passengers: number; staff: number; with_offers: number; llm_written: number;
    by_language: Record<string, number>; by_subject: Record<string, number>; by_channel: Record<string, number>;
  }>(`/incidents/${id}/notifications/stats`),
  incidentNotifications: (id: string, recipient_type = "passenger", limit = 20) =>
    req<{ total: number; items: Notification[] }>(
      `/incidents/${id}/notifications?recipient_type=${recipient_type}&limit=${limit}`),

  staffRoles: () => req<{ roles: { id: string; label: string }[]; stations: { code: string; name: string }[];
                          open_task_counts: Record<string, number> }>("/staff/roles"),
  tasks: (p: { role?: string; station?: string }) => {
    const q = new URLSearchParams();
    if (p.role) q.set("role", p.role);
    if (p.station !== undefined) q.set("station", p.station);
    return req<Task[]>(`/tasks?${q}`);
  },
  ackTask: (id: string) => post<unknown>(`/tasks/${id}/ack`),
  doneTask: (id: string) => post<unknown>(`/tasks/${id}/done`),

  workOrders: () => req<WorkOrder[]>("/ops/work-orders"),
  startWorkOrder: (id: string) => post<WorkOrder>(`/work-orders/${id}/start`),
  repairUpdate: (id: string, eta_minutes: number, note?: string) =>
    post<unknown>(`/work-orders/${id}/repair-update`, { eta_minutes, note }),
  restore: (id: string) => post<unknown>(`/work-orders/${id}/restore`),

  travellers: (q?: string) => req<{ id: string; name: string; language: string; channel: string;
                                    priority: string[]; messages: number }[]>(
    `/travellers${q ? `?q=${encodeURIComponent(q)}` : ""}`),
  traveller: (id: string) => req<Traveller>(`/travellers/${id}`),
  travellerNotifications: (id: string) => req<Notification[]>(`/travellers/${id}/notifications`),
  travellerOffers: (id: string) => req<Offer[]>(`/travellers/${id}/offers`),
  acceptOffer: (id: string) => post<Offer>(`/offers/${id}/accept`),
};

export const streamUrl = `${BASE}/events/stream`;
