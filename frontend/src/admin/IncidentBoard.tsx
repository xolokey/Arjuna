import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { useResource } from "../live";
import { Badge, ErrorBox, Icon, SeverityBadge, Spinner, Stat, StateBadge, cx, hhmm } from "../components/ui";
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
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[28px] font-bold leading-tight tracking-tight text-slate-900 sm:text-[34px]">Operations overview</h1>
          <p className="mt-1 text-sm text-slate-500">Incident board · highest severity first · updates arrive live</p>
        </div>
        <Link to="/admin/simulator"
          className="inline-flex h-9 items-center gap-1.5 rounded-full bg-slate-200/70 px-4 text-[15px] font-medium text-brand-600 transition-colors hover:bg-slate-200">
          <Icon name="activity" />Simulator &amp; feeds
        </Link>
      </div>
      <ErrorBox error={error} />
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-6">
        <Stat icon="flag" label="Awaiting decision" value={decide.length} tone={decide.length ? "amber" : undefined} />
        <Stat icon="bell" label="Escalated" value={all.filter((i) => i.escalated && ACTIVE.has(i.state)).length}
          tone={all.some((i) => i.escalated && ACTIVE.has(i.state)) ? "red" : undefined} />
        <Stat icon="activity" label="Active incidents" value={decide.length + active.length} />
        <Stat icon="users" label="Travellers affected" value={paxAffected} />
        <Stat icon="clock" label="Simulation clock" value={h?.sim_clock ? hhmm(h.sim_clock) : "—"} sub="UTC, ops day" />
        <Stat icon="cpu" label="AI reasoning" value={h?.llm.provider === "none" ? "Rules" : h?.llm.provider ?? "—"}
          sub={h ? (h.llm.circuit_open ? "paused after errors" : h.llm.model ? <ModelChain chain={h.llm.model} /> : "no key: rule-based") : undefined} />
      </div>

      {all.length === 0 && (
        <div className="relative overflow-hidden rounded-2xl border border-slate-200/70 bg-white px-6 py-14 text-center shadow-card">
          <div aria-hidden="true" className="absolute inset-x-0 top-0 h-32 bg-gradient-to-b from-emerald-50/80 to-transparent" />
          <div className="relative mx-auto grid h-14 w-14 place-items-center rounded-2xl bg-emerald-100 text-emerald-600 ring-8 ring-emerald-50">
            <Icon name="shield" className="h-6 w-6" />
          </div>
          <h2 className="relative mt-5 text-lg font-semibold tracking-tight text-slate-900">All clear: the network is running normally</h2>
          <p className="relative mx-auto mt-1.5 max-w-md text-sm text-slate-500">
            No incidents yet. Start one from the <Link to="/admin/simulator" className="font-medium text-brand-600 underline underline-offset-2 hover:text-brand-700">simulator</Link>,
            or wait for a live feed event.
          </p>
        </div>
      )}

      {decide.length > 0 && <Section title="Needs your decision" items={decide} highlight />}
      {active.length > 0 && <Section title="In progress" items={active} />}
      {closed.length > 0 && <Section title="Closed" items={closed} muted />}
    </div>
  );
}

/** "a > b > c" failover chain → primary model plus a count of backups (full chain on hover). */
function ModelChain({ chain }: { chain: string }) {
  const models = chain.split(" > ");
  return (
    <span title={chain} className="block truncate">
      {models[0].split(":").pop()}{models.length > 1 && <span className="text-slate-400"> +{models.length - 1} backup{models.length > 2 ? "s" : ""}</span>}
    </span>
  );
}

const SEV_STRIPE = { P1: "bg-rose-500", P2: "bg-orange-500", P3: "bg-amber-400", P4: "bg-slate-300" };

function Section({ title, items, highlight, muted }: { title: string; items: IncidentSummary[]; highlight?: boolean; muted?: boolean }) {
  return (
    <section aria-label={title}>
      <div className="mb-2 flex items-center gap-2 px-1">
        {highlight && <span aria-hidden="true" className="relative flex h-2.5 w-2.5">
          <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-amber-400 opacity-60" />
          <span className="relative inline-flex h-2.5 w-2.5 rounded-full bg-amber-500" />
        </span>}
        <h2 className={cx("text-sm font-semibold tracking-tight", highlight ? "text-amber-900" : "text-slate-700")}>{title}</h2>
        <span className={cx("rounded-full px-2 py-0.5 text-xs font-semibold tabular-nums",
          highlight ? "bg-amber-100 text-amber-800" : "bg-slate-200/70 text-slate-600")}>{items.length}</span>
      </div>
      <ul className={cx("overflow-hidden rounded-xl border bg-white shadow-card divide-y divide-slate-100",
        highlight ? "border-amber-200 ring-1 ring-amber-100" : "border-slate-200/80")}>
        {items.map((i) => {
          const escalated = i.escalated && ACTIVE.has(i.state);
          return (
            <li key={i.id} className="animate-pop-in">
              <Link to={`/admin/incidents/${i.id}`} viewTransition
                className={cx("group relative flex flex-wrap items-center gap-x-4 gap-y-2 py-3 pl-5 pr-4 transition-colors hover:bg-slate-50",
                  muted && "opacity-60 hover:opacity-100", escalated && "bg-rose-50/60 hover:bg-rose-50")}>
                <span aria-hidden="true" className={cx("absolute inset-y-0 left-0 w-1", SEV_STRIPE[i.severity])} />
                <SeverityBadge s={i.severity} />
                <div className="min-w-0 flex-1 basis-56">
                  <div className="truncate font-medium text-slate-900 group-hover:text-brand-700">{i.title}</div>
                  <div className="mt-0.5 flex flex-wrap items-center gap-x-2 text-xs text-slate-500">
                    <span className="font-mono">{i.id}</span>
                    <span aria-hidden="true">·</span>
                    <span className="inline-flex items-center gap-1"><Icon name="clock" className="h-3 w-3" />opened {hhmm(i.created_at)} UTC</span>
                    {i.plan_versions > 0 && <><span aria-hidden="true">·</span><span>plan v{i.plan_versions}</span></>}
                  </div>
                </div>
                {i.impact && (
                  <dl className="hidden items-center gap-5 text-xs lg:flex">
                    <Metric label="services" value={i.impact.services_affected} />
                    <Metric label="cancelled" value={i.impact.services_cancelled} warn={i.impact.services_cancelled > 0} />
                    <Metric label="travellers" value={i.impact.pax_affected.toLocaleString()} />
                    <Metric label="crew breaches" value={i.impact.crew_duty_breaches} warn={i.impact.crew_duty_breaches > 0} />
                  </dl>
                )}
                <div className="flex items-center gap-1.5">
                  {escalated && <Badge tone="red" dot>escalated</Badge>}
                  {i.replan_pending && <Badge tone="blue">re-plan</Badge>}
                  <StateBadge s={i.state} />
                  <Icon name="arrowRight" className="ml-1 text-slate-300 transition-transform group-hover:translate-x-0.5 group-hover:text-slate-500" />
                </div>
              </Link>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function Metric({ label, value, warn }: { label: string; value: ReactNode; warn?: boolean }) {
  return (
    <div className="flex flex-col items-end leading-tight">
      <dd className={cx("text-sm font-semibold tabular-nums", warn ? "text-rose-600" : "text-slate-800")}>{value}</dd>
      <dt className="text-[11px] text-slate-500">{label}</dt>
    </div>
  );
}
