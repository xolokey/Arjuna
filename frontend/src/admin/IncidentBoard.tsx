import { Link } from "react-router-dom";
import { api } from "../api";
import { useResource } from "../live";
import { Badge, Card, Empty, ErrorBox, SeverityBadge, Spinner, Stat, StateBadge, cx, hhmm } from "../components/ui";
import type { IncidentSummary } from "../types";

const ACTIVE = new Set(["watch", "verified", "analyzed", "awaiting_approval", "executing", "monitoring"]);
const SEV_ORDER = { P1: 0, P2: 1, P3: 2, P4: 3 };

export default function IncidentBoard() {
  const { data, error, loading } = useResource(() => api.incidents(), [],
    ["incident.", "plan.", "notifications.", "work_order."]);
  const health = useResource(() => api.health(), [], ["feed.event", "plan."]);

  if (loading && !data) return <Spinner />;
  const all = data ?? [];
  const sorted = [...all].sort((a, b) => SEV_ORDER[a.severity] - SEV_ORDER[b.severity] || b.created_at.localeCompare(a.created_at));
  const decide = sorted.filter((i) => i.state === "awaiting_approval");
  const active = sorted.filter((i) => ACTIVE.has(i.state) && i.state !== "awaiting_approval");
  const closed = sorted.filter((i) => !ACTIVE.has(i.state));
  const paxAffected = [...decide, ...active].reduce((n, i) => n + (i.impact?.pax_affected ?? 0), 0);
  const h = health.data;

  return (
    <div className="space-y-4">
      <ErrorBox error={error} />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
        <Stat label="Awaiting decision" value={decide.length} tone={decide.length ? "amber" : undefined} />
        <Stat label="Escalated" value={all.filter((i) => i.escalated && ACTIVE.has(i.state)).length}
          tone={all.some((i) => i.escalated && ACTIVE.has(i.state)) ? "red" : undefined} />
        <Stat label="Active incidents" value={decide.length + active.length} />
        <Stat label="Travellers affected" value={paxAffected.toLocaleString()} />
        <Stat label="Simulation clock" value={h?.sim_clock ? hhmm(h.sim_clock) : "—"} sub="UTC, ops day" />
        <Stat label="AI reasoning" value={h?.llm.provider === "none" ? "Rules" : h?.llm.provider ?? "—"}
          sub={h ? (h.llm.circuit_open ? "paused after errors" : h.llm.model ?? "no key: rule-based") : undefined} />
      </div>

      {all.length === 0 && (
        <Empty>
          No incidents yet. Start one from the <Link to="/admin/simulator" className="text-indigo-600 underline">simulator</Link>,
          or wait for a live feed event.
        </Empty>
      )}

      {decide.length > 0 && <Section title="Needs your decision" items={decide} highlight />}
      {active.length > 0 && <Section title="In progress" items={active} />}
      {closed.length > 0 && <Section title="Closed" items={closed} muted />}
    </div>
  );
}

function Section({ title, items, highlight, muted }: { title: string; items: IncidentSummary[]; highlight?: boolean; muted?: boolean }) {
  return (
    <Card title={`${title} (${items.length})`}>
      <ul className="divide-y divide-slate-100">
        {items.map((i) => (
          <li key={i.id}>
            <Link to={`/admin/incidents/${i.id}`}
              className={cx("flex flex-wrap items-center gap-3 rounded-lg px-2 py-2.5 hover:bg-slate-50", muted && "opacity-60",
                highlight && i.escalated && "bg-rose-50/60")}>
              <SeverityBadge s={i.severity} />
              <div className="min-w-0 flex-1">
                <div className="truncate font-medium">{i.title}</div>
                <div className="text-xs text-slate-500">
                  {i.id} · opened {hhmm(i.created_at)} UTC
                  {i.plan_versions > 0 && ` · plan v${i.plan_versions}`}
                </div>
              </div>
              {i.impact && (
                <div className="hidden gap-4 text-xs text-slate-600 md:flex">
                  <span><b>{i.impact.services_affected}</b> services</span>
                  <span><b>{i.impact.services_cancelled}</b> cancelled</span>
                  <span><b>{i.impact.pax_affected.toLocaleString()}</b> travellers</span>
                  <span><b>{i.impact.crew_duty_breaches}</b> crew breaches</span>
                </div>
              )}
              {i.escalated && ACTIVE.has(i.state) && <Badge tone="red">escalated</Badge>}
              {i.replan_pending && <Badge tone="blue">re-plan</Badge>}
              <StateBadge s={i.state} />
            </Link>
          </li>
        ))}
      </ul>
    </Card>
  );
}
