// Shapes returned by the FastAPI backend (subset the UI uses).

export type IncidentState =
  | "watch" | "verified" | "analyzed" | "awaiting_approval" | "executing"
  | "monitoring" | "resolved" | "rejected" | "dismissed";
export type Severity = "P1" | "P2" | "P3" | "P4";
export type Source = "rules" | "llm";

export interface ImpactSummary {
  services_affected: number; flights_affected: number; trains_affected: number;
  services_cancelled: number; services_delayed: number; direct: number; knock_on: number;
  max_delay_min: number; avg_delay_min: number; pax_affected: number; pax_cancelled: number;
  pax_missed_connection: number; pax_delayed: number; pax_needing_reaccommodation: number;
  priority_pax: number; priority_breakdown: Record<string, number>;
  crew_pairings_affected: number; crew_duty_breaches: number;
}

export interface IncidentSummary {
  id: string; title: string; state: IncidentState; severity: Severity; location: string | null;
  asset_id: string | null; created_at: string; updated_at: string; escalated: boolean;
  replan_pending: boolean; plan_versions: number; approved_option_id: string | null;
  impact: ImpactSummary | null; recommended_option_id: string | null;
}

export interface Assessment {
  disruption_type: string; location: string | null; asset_id: string | null; segment: string | null;
  capacity_factor: number; window_start: string; window_end: string; severity: Severity;
  detection_confidence: number; corroborating_sources: string[]; is_genuine: boolean;
  reasoning: string; reasoning_source: Source;
}

export interface ServiceImpact {
  service_id: string; mode: string; origin: string; destination: string; sched_dep: string;
  new_dep: string | null; new_arr: string | null; delay_min: number; cancelled: boolean;
  cause: "direct" | "knock_on"; pax_count: number;
}

export interface CrewImpact {
  pairing_id: string; crew_ids: string[]; mode: string; duty_min_planned: number; duty_min_new: number;
  max_duty_min: number; breach: boolean; breach_service: string | null;
}

export interface PaxImpact {
  passenger_id: string; booking_id: string; name: string; priority_reasons: string[];
  reason: "cancelled" | "missed_connection" | "delayed"; affected_service: string;
  final_destination: string; est_arrival_delay_min: number | null;
}

export interface WorkOrder {
  id: string; asset_id: string; fault_code: string; probable_cause: string; recommended_team: string;
  parts: string[]; priority: Severity; repair_p50_min: number; repair_p90_min: number;
  repair_window_start: string; repair_window_end_p50: string; repair_window_end_p90: string;
  confidence: number; status: "open" | "dispatched" | "in_progress" | "closed"; reasoning_source: Source;
}

export interface PlanAction {
  id: string; type: string; description: string; from_service: string | null; to_services: string[];
  service_id: string | null; cost: number; assignee_role: string; station: string | null;
  passenger_count: number; booking_count: number; extra: Record<string, unknown>;
}

export interface OptionMetrics {
  pax_disrupted: number; pax_reaccommodated: number; pax_unaccommodated: number;
  priority_pax_protected: number; priority_pax_total: number; avg_arrival_delay_min: number;
  avg_delay_incl_overnight_min: number; total_cost: number; crew_breaches_total: number;
  crew_breaches_resolved: number; services_cancelled: number; constraint_violations: number;
  feasibility: number;
}

export interface Confidence {
  detection: number; feasibility: number; estimate_certainty: number; model_assessment: number; total: number;
}

export interface RecoveryOption {
  id: string; code: "A" | "B" | "C" | "D"; name: string; strategy: string; actions: PlanAction[];
  metrics: OptionMetrics; utility: number; confidence: Confidence; pros: string[]; cons: string[];
  explanation: string; explanation_source: Source;
}

export interface PlanDiff {
  window_end: { old: string; new: string };
  impact_delta: Record<string, number>;
  recommended: { old: string; new: string; changed: boolean };
  new_services: string[];
}

export interface PlanVersion {
  version: number; created_at: string; trigger_event_ids: string[]; assessment: Assessment;
  impact: { services: ServiceImpact[]; passengers: string; crew: CrewImpact[]; summary: ImpactSummary;
            narrative: string; key_risks: string[]; narrative_source: Source };
  work_order: WorkOrder | null; options: RecoveryOption[]; recommended_option_id: string;
  recommendation_rationale: string; diff_from_previous: PlanDiff | null; controller_note: string | null;
  ai_status: "off" | "pending" | "done" | "partial"; ai_notes: string[];
}

export interface Incident {
  id: string; created_at: string; updated_at: string; state: IncidentState; title: string;
  severity: Severity; location: string | null; asset_id: string | null; segment: string | null;
  event_ids: string[]; plans: PlanVersion[]; approved_plan_version: number | null;
  approved_option_id: string | null; escalated: boolean; replan_pending: boolean;
}

export interface Task {
  id: string; incident_id: string; plan_version: number; action_id: string | null; role: string;
  station: string | null; title: string; detail: string; order: number; depends_on: string[];
  status: "blocked" | "sent" | "acknowledged" | "done" | "escalated"; created_at: string;
  sent_at: string | null; acknowledged_at: string | null;
  incident_title?: string; severity?: Severity;
  waiting_for?: { id: string; title: string; status: string }[];
}

export interface Notification {
  id: string; incident_id: string; recipient_type: "passenger" | "staff"; recipient_id: string;
  channel: string; language: string; subject: string; body: string; offer_ids: string[];
  created_at: string; delivery_status: string; source: Source;
}

export interface Offer {
  id: string; incident_id: string; booking_id: string; passenger_id: string; keep_legs: string[];
  legs: string[]; mode_summary: string; est_arrival: string; is_assigned: boolean;
  status: "open" | "accepted" | "expired" | "unavailable"; seats_available: number;
}

export interface Service {
  id: string; mode: string; operator: string; origin: string; destination: string;
  sched_dep: string; sched_arr: string; est_dep: string; est_arr: string; capacity: number;
  booked: number; status: string; origin_loc?: string | null; destination_loc?: string | null; operator_name?: string | null;
}

export interface Traveller {
  passenger: { id: string; name: string; language: string; channel: string; contact: string; tier: string;
               prm: boolean; unaccompanied_minor: boolean; medical: boolean; party_id: string | null };
  bookings: { id: string; legs: string[]; origin: string; destination: string; status: string;
              legs_detail: Service[] }[];
}

export interface LiveMessage { seq: number; at: string; type: string; data: any }

export interface Health {
  status: string;
  llm: { provider: string; model: string | null; calls: number; failures: number; circuit_open: boolean;
         last_error: string | null; last_latency_s: number | null; last_provider_used: string | null;
         failovers: number };
  queue_depth: number; events_processed: number; processing_errors: number; subscribers: number;
  sim_clock: string | null; live_weather: { last_poll: string | null; last_error: string | null } | null;
  ops: Record<string, number | string>;
  persistence?: { backend: "postgres" | "sqlite-fallback"; error: string | null; run_id?: number;
                  pending_batches?: number; batches_written?: number; last_write?: string | null };
}
