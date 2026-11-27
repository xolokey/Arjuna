import { useEffect, useState } from "react";
import { api } from "../api";
import { useLiveEvent, useResource } from "../live";
import { Badge, Button, Card, ErrorBox, Icon, Modal, Skeleton, cx, hhmm } from "../components/ui";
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
  useLiveEvent([""], (m) => { if (m.seq >= 0) setEvents((x) => (x.some((e) => e.seq === m.seq) ? x : [m, ...x].slice(0, 200))); });

  async function run(name: string) {
    setRunning(name); setError(null);
    try { await api.runScenario(name, speed); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { window.setTimeout(() => setRunning(null), 1500); }
  }

  const h = health.data;
  return (
    <div className="space-y-5">
    <div className="flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-[28px] font-bold leading-tight tracking-tight text-slate-900 sm:text-[34px]">Simulator &amp; feeds</h1>
        <p className="text-sm text-slate-500">Inject scenarios into the live feeds and watch every event the system emits.</p>
      </div>
      {h && (
        <div className="flex items-center gap-2 rounded-lg border border-slate-200/80 bg-white px-3 py-1.5 text-sm shadow-card">
          <Icon name="clock" className="text-slate-400" />
          <span className="text-slate-500">Sim clock</span>
          <span className="font-semibold tabular-nums text-slate-900">{h.sim_clock ? `${hhmm(h.sim_clock)} UTC` : "not started"}</span>
        </div>
      )}
    </div>
    <div className="grid gap-4 lg:grid-cols-5">
      <div className="min-w-0 space-y-4 lg:col-span-2">
        <Card title="Scenarios" actions={
          <div className="flex items-center gap-2">
          <label className="flex items-center gap-1.5 text-xs font-medium text-slate-500">
            Speed
            <select value={speed} onChange={(e) => setSpeed(Number(e.target.value))} className="field h-7 px-2 py-0 text-xs">
              <option value={0.5}>0.5×</option><option value={1}>1×</option><option value={5}>5×</option><option value={50}>instant</option>
            </select>
          </label>
          <Button size="sm" variant="secondary" onClick={() => setConfirmReset(true)}>Reset simulation</Button>
          </div>}>
          <ErrorBox error={error} />
          <p className="mb-3 text-xs text-slate-500">Suggested demo order is numbered. The simulation clock only moves forward.</p>
          <ul className="space-y-2">
            {scenarios.data?.map((s) => {
              const story = STORY[s.name];
              const step = story?.match(/^(\d) · (.*)$/);
              return (
                <li key={s.name} className={cx("group flex items-center gap-3 rounded-xl border p-3 transition-colors",
                  running === s.name ? "border-brand-300 bg-brand-50/60" : "border-slate-200/80 bg-white hover:border-slate-300 hover:bg-slate-50/60")}>
                  <span aria-hidden="true" className={cx("grid h-8 w-8 shrink-0 place-items-center rounded-lg text-xs font-bold",
                    step ? "bg-brand-600 text-white" : "bg-slate-100 text-slate-400")}>{step ? step[1] : "•"}</span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-sm font-semibold text-slate-900">{s.name}</span>
                      {story && <Badge tone={step ? "violet" : "slate"}>{story}</Badge>}
                    </div>
                    <div className="mt-0.5 text-xs leading-relaxed text-slate-500">{s.description}</div>
                  </div>
                  <Button size="sm" variant={running === s.name ? "success" : "primary"} disabled={running === s.name} onClick={() => run(s.name)}>
                    {running === s.name ? <><Icon name="check" className="h-3 w-3" />Sent</> : "Run"}
                  </Button>
                </li>
              );
            })}
          </ul>
        </Card>

        <Card title="System" actions={h && (h.processing_errors || h.llm.circuit_open || h.persistence?.error
          ? <Badge tone="red" dot>attention</Badge> : <Badge tone="green" dot>healthy</Badge>)}>
          {!h ? <div className="space-y-2">{[0, 1, 2, 3, 4].map((i) => <Skeleton key={i} className="h-4" />)}</div> : (
            <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2 text-sm [&>dd]:min-w-0 [&>dd]:break-words [&>dd]:font-medium [&>dd]:text-slate-800 [&>dd]:tabular-nums">
              <dt className="text-slate-500">Simulation clock</dt><dd>{h.sim_clock ? `${hhmm(h.sim_clock)} UTC` : "not started"}</dd>
              <dt className="text-slate-500">Ops day</dt><dd>{String(h.ops.ops_date)}</dd>
              <dt className="text-slate-500">Network</dt><dd>{String(h.ops.flights)} flights · {String(h.ops.trains)} trains</dd>
              <dt className="text-slate-500">Travellers</dt><dd>{Number(h.ops.passengers).toLocaleString()}</dd>
              <dt className="text-slate-500">Events processed</dt><dd>{h.events_processed}{h.processing_errors ? ` (${h.processing_errors} errors)` : ""}</dd>
              <dt className="text-slate-500">AI provider</dt>
              <dd>{h.llm.provider === "none" ? "none (rule-based)" : `${h.llm.provider} · ${h.llm.model}`}
                {h.llm.circuit_open && <span className="ml-1.5"><Badge tone="red">paused</Badge></span>}</dd>
              <dt className="text-slate-500">AI calls / failures</dt><dd>{h.llm.calls} / {h.llm.failures}
                {h.llm.failovers > 0 && ` · ${h.llm.failovers} via backup`}</dd>
              <dt className="text-slate-500">Last AI call</dt>
              <dd>{h.llm.last_latency_s !== null ? `${h.llm.last_latency_s}s` : "—"}{h.llm.last_provider_used ? ` · ${h.llm.last_provider_used}` : ""}</dd>
              <dt className="text-slate-500">Database</dt>
              <dd>
                {h.persistence?.backend === "postgres"
                  ? <span className="inline-flex flex-wrap items-center gap-1.5"><Badge tone={h.persistence.error ? "red" : "green"} dot>PostgreSQL</Badge>
                      <span className="text-xs font-normal text-slate-500">run {h.persistence.run_id} · {h.persistence.last_write ? `saved ${hhmm(h.persistence.last_write)}` : "up to date"}</span></span>
                  : <span className="inline-flex flex-wrap items-center gap-1.5"><Badge tone="amber" dot>Local SQLite</Badge>
                      <span className="text-xs font-normal text-slate-500">state is not kept across restarts</span></span>}
                {h.persistence?.error && <div className="mt-1 text-xs font-normal text-[#d70015]">{h.persistence.error}</div>}
              </dd>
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

      <Card title={<span className="flex items-center gap-2">Live event stream
          <span className="rounded-full bg-slate-100 px-2 py-0.5 text-xs font-semibold tabular-nums text-slate-600">{events.length}</span></span>}
        className="min-w-0 self-start lg:sticky lg:top-20 lg:col-span-3" bodyClassName="p-0"
        actions={<div className="hidden flex-wrap gap-1 sm:flex">
          {LEGEND.map(([label, cls]) => (
            <span key={label} className="inline-flex items-center gap-1 text-[11px] text-slate-500">
              <span aria-hidden="true" className={cx("h-2 w-2 rounded-full", cls)} />{label}
            </span>
          ))}
        </div>}>
        <ul aria-live="polite" aria-relevant="additions" className="max-h-[70vh] divide-y lg:h-[calc(100dvh-15rem)] lg:max-h-none divide-slate-100 overflow-y-auto font-mono text-xs">
          {events.length === 0 && (
            <li className="flex items-center justify-center gap-2 px-4 py-10 font-sans text-sm text-slate-400">
              <span className="h-2 w-2 animate-pulse rounded-full bg-slate-300" />Waiting for events…
            </li>
          )}
          {events.map((e) => {
            const c = category(e.type);
            return (
              <li key={e.seq} className={cx("flex items-start gap-3 py-1.5 pl-3 pr-4 transition-colors hover:bg-slate-50", e.seq === events[0]?.seq && "animate-fade-in")}>
                <span aria-hidden="true" className={cx("mt-1 h-full w-0.5 self-stretch rounded-full", c.bar)} />
                <span className="shrink-0 tabular-nums text-slate-400">{new Date(e.at).toISOString().slice(11, 19)}</span>
                <span className={cx("w-44 shrink-0 font-semibold", c.text)}>{e.type}</span>
                <span className="min-w-0 truncate text-slate-600" title={describe(e)}>{describe(e)}</span>
              </li>
            );
          })}
        </ul>
      </Card>
    </div>
    </div>
  );
}

const CATEGORY = {
  feed: { bar: "bg-sky-400", text: "text-sky-700" },
  alert: { bar: "bg-rose-500", text: "text-rose-700" },
  plan: { bar: "bg-amber-400", text: "text-amber-700" },
  incident: { bar: "bg-violet-400", text: "text-violet-700" },
  execution: { bar: "bg-emerald-400", text: "text-emerald-700" },
  other: { bar: "bg-slate-300", text: "text-slate-700" },
};
const LEGEND: [string, string][] = [
  ["feed", CATEGORY.feed.bar], ["incident", CATEGORY.incident.bar], ["plan", CATEGORY.plan.bar],
  ["execution", CATEGORY.execution.bar], ["alert", CATEGORY.alert.bar],
];

function category(t: string) {
  if (t.startsWith("feed")) return CATEGORY.feed;
  if (t === "incident.escalated" || t === "error") return CATEGORY.alert;
  if (t.startsWith("plan")) return CATEGORY.plan;
  if (t.startsWith("incident")) return CATEGORY.incident;
  if (t.startsWith("task") || t.startsWith("notifications") || t.startsWith("offer") || t.startsWith("work_order")) return CATEGORY.execution;
  return CATEGORY.other;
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
