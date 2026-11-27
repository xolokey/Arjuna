import { useEffect, useState } from "react";
import { api } from "../api";
import { useLiveEvent, useResource } from "../live";
import { Badge, Button, Card, ErrorBox, Modal, cx, hhmm } from "../components/ui";
import type { LiveMessage } from "../types";

// Suggested demo order: each step builds on the previous one.
// Ordered by time of day: the simulation clock only moves forward.
const STORY: Record<string, string> = {
  rail_signal_failure: "1 · 09:40",
  rail_repair_extended: "2 · after approving 1",
  storm_hub: "3 · 13:00",
  rail_restored: "4 · 14:20, then resolve",
  false_alarm: "double-check demo",
  runway_failure: "extra",
  jet_bridge: "extra",
};

export default function Simulator() {
  const scenarios = useResource(() => api.scenarios(), []);
  const health = useResource(() => api.health(), [], ["feed.event", "plan.", "incident."]);
  const [events, setEvents] = useState<LiveMessage[]>([]);
  const [running, setRunning] = useState<string | null>(null);
  const [speed, setSpeed] = useState(1);
  const [error, setError] = useState<string | null>(null);
  const [confirmReset, setConfirmReset] = useState(false);
  const [resetting, setResetting] = useState(false);

  useEffect(() => { api.recentEvents(80).then((e) => setEvents(e.reverse())).catch(() => {}); }, []);
  useLiveEvent([""], (m) => setEvents((x) => (x.some((e) => e.seq === m.seq) ? x : [m, ...x].slice(0, 200))));

  async function run(name: string) {
    setRunning(name); setError(null);
    try { await api.runScenario(name, speed); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { window.setTimeout(() => setRunning(null), 1500); }
  }

  const h = health.data;
  return (
    <div className="grid gap-4 lg:grid-cols-5">
      <div className="space-y-4 lg:col-span-2">
        <Card title="Scenarios" actions={
          <div className="flex items-center gap-3">
          <Button size="sm" variant="secondary" onClick={() => setConfirmReset(true)}>Reset simulation</Button>
          <label className="flex items-center gap-2 text-xs text-slate-500">
            Speed
            <select value={speed} onChange={(e) => setSpeed(Number(e.target.value))} className="rounded border border-slate-300 px-1 py-0.5">
              <option value={0.5}>0.5×</option><option value={1}>1×</option><option value={5}>5×</option><option value={50}>instant</option>
            </select>
          </label>
          </div>}>
          <ErrorBox error={error} />
          <ul className="space-y-2">
            {scenarios.data?.map((s) => (
              <li key={s.name} className="flex items-center gap-3 rounded-lg border border-slate-100 p-3">
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-sm font-medium">{s.name}</span>
                    {STORY[s.name] && <Badge tone="violet">{STORY[s.name]}</Badge>}
                  </div>
                  <div className="text-xs text-slate-500">{s.description}</div>
                </div>
                <Button size="sm" disabled={running === s.name} onClick={() => run(s.name)}>
                  {running === s.name ? "Sent" : "Run"}
                </Button>
              </li>
            ))}
          </ul>
        </Card>

        <Card title="System">
          {h && (
            <dl className="grid grid-cols-2 gap-y-1 text-sm">
              <dt className="text-slate-500">Simulation clock</dt><dd>{h.sim_clock ? `${hhmm(h.sim_clock)} UTC` : "not started"}</dd>
              <dt className="text-slate-500">Ops day</dt><dd>{String(h.ops.ops_date)}</dd>
              <dt className="text-slate-500">Network</dt><dd>{String(h.ops.flights)} flights · {String(h.ops.trains)} trains</dd>
              <dt className="text-slate-500">Travellers</dt><dd>{Number(h.ops.passengers).toLocaleString()}</dd>
              <dt className="text-slate-500">Events processed</dt><dd>{h.events_processed}{h.processing_errors ? ` (${h.processing_errors} errors)` : ""}</dd>
              <dt className="text-slate-500">AI provider</dt>
              <dd>{h.llm.provider === "none" ? "none (rule-based)" : `${h.llm.provider} · ${h.llm.model}`}
                {h.llm.circuit_open && <Badge tone="red">paused</Badge>}</dd>
              <dt className="text-slate-500">AI calls / failures</dt><dd>{h.llm.calls} / {h.llm.failures}
                {h.llm.failovers > 0 && ` · ${h.llm.failovers} via backup`}</dd>
              <dt className="text-slate-500">Last AI call</dt>
              <dd>{h.llm.last_latency_s !== null ? `${h.llm.last_latency_s}s` : "—"}{h.llm.last_provider_used ? ` · ${h.llm.last_provider_used}` : ""}</dd>
              <dt className="text-slate-500">Live weather</dt>
              <dd>{h.live_weather ? (h.live_weather.last_error ? `error: ${h.live_weather.last_error}` : `last poll ${hhmm(h.live_weather.last_poll)}`) : "off"}</dd>
            </dl>
          )}
        </Card>
      </div>

      <Modal open={confirmReset} onClose={() => setConfirmReset(false)} title="Reset the simulation?">
        <p className="text-sm text-slate-600">
          Clears all incidents, plans, tasks, messages and rebookings, and restores the original schedule and
          travellers. The simulation clock restarts. The audit log is kept. All open tabs refresh.
        </p>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setConfirmReset(false)}>Cancel</Button>
          <Button variant="danger" disabled={resetting} onClick={async () => {
            setResetting(true); setError(null);
            try { await api.resetSimulation(); setConfirmReset(false); }
            catch (e) { setError(e instanceof Error ? e.message : String(e)); setResetting(false); }
          }}>{resetting ? "Resetting…" : "Reset"}</Button>
        </div>
      </Modal>

      <Card title="Live event stream" className="lg:col-span-3">
        <ul className="max-h-[75vh] space-y-1 overflow-y-auto font-mono text-xs">
          {events.length === 0 && <li className="text-slate-400">Waiting for events…</li>}
          {events.map((e) => (
            <li key={e.seq} className={cx("flex gap-2 rounded px-2 py-1", tone(e.type))}>
              <span className="text-slate-400">{new Date(e.at).toISOString().slice(11, 19)}</span>
              <span className="w-44 shrink-0 font-semibold">{e.type}</span>
              <span className="truncate text-slate-600">{describe(e)}</span>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}

function tone(t: string) {
  if (t.startsWith("feed")) return "bg-sky-50";
  if (t === "incident.escalated" || t === "error") return "bg-rose-50";
  if (t.startsWith("plan")) return "bg-amber-50";
  if (t.startsWith("incident")) return "bg-violet-50";
  if (t.startsWith("task") || t.startsWith("notifications") || t.startsWith("offer")) return "bg-emerald-50";
  return "bg-slate-50";
}

function describe(e: LiveMessage): string {
  const d = e.data ?? {};
  switch (e.type) {
    case "feed.event":
      return [d.source, d.kind, d.location, d.asset_id, d.service_id, d.phenomenon, d.asset_status, d.reported_status,
        d.reported_delay_min && `${d.reported_delay_min}m`, d.note].filter(Boolean).join(" · ");
    case "incident.state": return `${d.id}: ${d.from} → ${d.to}${d.reason ? ` (${String(d.reason).slice(0, 80)})` : ""}`;
    case "incident.detected": return `${d.id} ${d.title} (${d.severity}, confidence ${d.confidence})`;
    case "incident.watch": return `${d.id} on watch, confidence ${d.confidence}`;
    case "plan.proposed": return `${d.id} v${d.version}: ${d.options?.map((o: any) => `${o.code} ${Math.round(o.confidence * 100)}%`).join(", ")}`;
    case "plan.enriched": return `${d.id} v${d.version}: AI review ${d.status} (${(d.applied ?? []).join(", ")})`;
    case "plan.executed": return `${d.id} v${d.version}: ${d.tasks} tasks, ${d.notifications} notifications, ${d.offers} offers`;
    case "notifications.sent": return `${d.passengers} travellers, ${d.offers} offers`;
    case "task.sent": case "task.updated": case "task.escalated": return `${d.role}@${d.station ?? "network"} · ${d.status} · ${String(d.detail).slice(0, 70)}`;
    case "work_order.created": case "work_order.updated": return `${d.id} ${d.asset_id} · ${d.status} · back by ${hhmm(d.repair_window_end_p50)}`;
    case "offer.accepted": return `${d.passenger_id} chose ${d.mode_summary}`;
    default: return JSON.stringify(d).slice(0, 140);
  }
}
