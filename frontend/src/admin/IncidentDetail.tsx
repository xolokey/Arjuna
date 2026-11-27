import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api";
import { useResource } from "../live";
import {
  Badge, Card, ErrorBox, Meter, SeverityBadge, SourceTag, Spinner, Stat, StateBadge, Tabs, cx, hhmm, human, mins,
} from "../components/ui";
import type { Incident, PlanVersion } from "../types";
import ImpactTab from "./ImpactTab";
import OptionsTab from "./OptionsTab";
import ExecutionTab from "./ExecutionTab";

type Tab = "situation" | "impact" | "options" | "execution" | "audit";

export default function IncidentDetail() {
  const { id = "" } = useParams();
  const { data: inc, error, loading } = useResource(() => api.incident(id), [id],
    ["incident.", "plan.", "work_order.", "notifications."]);
  const [version, setVersion] = useState<number | null>(null);
  const [tab, setTab] = useState<Tab | null>(null);
  const lastCount = useRef(0);

  // Follow the newest plan version automatically when a re-plan arrives.
  useEffect(() => {
    if (!inc) return;
    if (inc.plans.length !== lastCount.current) {
      if (version === null || version === lastCount.current) setVersion(inc.plans.length || null);
      lastCount.current = inc.plans.length;
    }
    if (tab === null) setTab(defaultTab(inc));
  }, [inc]); // eslint-disable-line react-hooks/exhaustive-deps

  if (loading && !inc) return <Spinner />;
  if (!inc) return <ErrorBox error={error ?? "Incident not found"} />;
  const plan = inc.plans.find((p) => p.version === version) ?? inc.plans[inc.plans.length - 1];
  const isLatest = !!plan && plan.version === inc.plans.length;
  const current = tab ?? "situation";

  return (
    <div className="space-y-4">
      <ErrorBox error={error} />
      <div className="flex flex-wrap items-start gap-3">
        <Link to="/admin" className="mt-1 text-sm text-slate-500 hover:text-slate-800">← Incidents</Link>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <SeverityBadge s={inc.severity} />
            <h1 className="text-xl font-semibold">{inc.title}</h1>
            <StateBadge s={inc.state} />
            {inc.escalated && <Badge tone="red">escalated: decision overdue</Badge>}
            {inc.replan_pending && <Badge tone="blue">new plan replaces the one being executed</Badge>}
            {plan?.ai_status === "pending" && <Badge tone="violet"><span className="mr-1 inline-block h-2 w-2 animate-pulse rounded-full bg-violet-500" />AI reviewing…</Badge>}
            {plan?.ai_status === "done" && <Badge tone="violet">AI reviewed</Badge>}
            {plan?.ai_status === "partial" && <Badge tone="slate" >AI review partial: some parts use rules</Badge>}
          </div>
          <div className="text-xs text-slate-500">
            {inc.id} · opened {hhmm(inc.created_at)} UTC · {inc.event_ids.length} feed events
            {inc.approved_option_id && ` · executing ${inc.approved_option_id} (v${inc.approved_plan_version})`}
          </div>
        </div>
        {inc.plans.length > 1 && (
          <div className="flex items-center gap-1 text-sm">
            <span className="text-slate-500">Plan version</span>
            {inc.plans.map((p) => (
              <button key={p.version} onClick={() => setVersion(p.version)}
                className={cx("rounded-md px-2 py-1", p.version === plan?.version ? "bg-slate-900 text-white" : "bg-white ring-1 ring-slate-200")}>
                v{p.version}
              </button>
            ))}
          </div>
        )}
      </div>

      {inc.state === "watch" && (
        <Card>
          <p className="text-sm text-slate-600">
            Signal detected, but confidence is below the threshold. The system is waiting for a second source
            (live service delays, another weather provider or telemetry) before it raises a plan. If nothing
            confirms it, it is dismissed automatically.
          </p>
        </Card>
      )}

      {plan && (
        <>
          {!isLatest && (
            <div className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-800">
              You are viewing an older plan (v{plan.version}). Decisions apply to the latest version only.
            </div>
          )}
          <Tabs<Tab> value={current} onChange={setTab} tabs={[
            { id: "situation", label: "Situation" },
            { id: "impact", label: `Impact (${plan.impact.summary.pax_affected.toLocaleString()} travellers)` },
            { id: "options", label: `Recovery options (${plan.options.length})` },
            { id: "execution", label: "Execution" },
            { id: "audit", label: "Audit trail" },
          ]} />
          {current === "situation" && <Situation inc={inc} plan={plan} />}
          {current === "impact" && <ImpactTab incidentId={inc.id} plan={plan} />}
          {current === "options" && <OptionsTab inc={inc} plan={plan} isLatest={isLatest} onDone={() => setTab("execution")} />}
          {current === "execution" && <ExecutionTab inc={inc} />}
          {current === "audit" && <AuditTab id={inc.id} />}
        </>
      )}
      {!plan && <AuditTab id={inc.id} />}
    </div>
  );
}

function defaultTab(inc: Incident): Tab {
  if (inc.state === "awaiting_approval") return "options";
  if (inc.state === "executing" || inc.state === "monitoring") return "execution";
  return "situation";
}

function Situation({ inc, plan }: { inc: Incident; plan: PlanVersion }) {
  const a = plan.assessment;
  const s = plan.impact.summary;
  const wo = plan.work_order;
  const rec = plan.options.find((o) => o.id === plan.recommended_option_id);
  return (
    <div className="grid gap-4 lg:grid-cols-3">
      <div className="space-y-4 lg:col-span-2">
        {plan.ai_notes.map((n, i) => (
          <div key={i} className="rounded-xl border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
            <span className="font-medium">AI advisory (not applied automatically): </span>{n}
          </div>
        ))}
        {plan.diff_from_previous && <DiffCard plan={plan} />}
        <Card title={<span className="flex items-center gap-2">Situation summary <SourceTag s={plan.impact.narrative_source} /></span>}>
          <p className="text-sm leading-relaxed">{plan.impact.narrative}</p>
          {plan.impact.key_risks.length > 0 && (
            <ul className="mt-3 space-y-1">
              {plan.impact.key_risks.map((r, i) => (
                <li key={i} className="flex gap-2 text-sm"><span className="text-rose-500">▲</span>{r}</li>
              ))}
            </ul>
          )}
        </Card>
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          <Stat label="Services affected" value={s.services_affected} sub={`${s.direct} direct · ${s.knock_on} knock-on`} />
          <Stat label="Cancelled" value={s.services_cancelled} tone={s.services_cancelled ? "red" : undefined} sub={`max delay ${mins(s.max_delay_min)}`} />
          <Stat label="Need rebooking" value={s.pax_needing_reaccommodation.toLocaleString()} sub={`${s.pax_missed_connection} missed connections`} />
          <Stat label="Crew breaches" value={s.crew_duty_breaches} tone={s.crew_duty_breaches ? "amber" : undefined} sub={`${s.crew_pairings_affected} pairings affected`} />
        </div>
        {rec && (
          <Card title="Recommendation">
            <div className="mb-1 font-medium">Option {rec.code}: {rec.name}</div>
            <p className="text-sm text-slate-600">{plan.recommendation_rationale}</p>
            {plan.controller_note && <p className="mt-2 text-sm text-slate-500">Controller note: “{plan.controller_note}”</p>}
          </Card>
        )}
      </div>

      <div className="space-y-4">
        <Card title={<span className="flex items-center gap-2">Detection <SourceTag s={a.reasoning_source} /></span>}>
          <dl className="mb-3 grid grid-cols-2 gap-y-1 text-sm">
            <dt className="text-slate-500">Type</dt><dd>{human(a.disruption_type)}</dd>
            <dt className="text-slate-500">Where</dt><dd>{a.segment ? `${a.segment} (${a.location})` : a.location}</dd>
            <dt className="text-slate-500">Window</dt><dd>{hhmm(a.window_start)}–{hhmm(a.window_end)} UTC</dd>
            <dt className="text-slate-500">Capacity</dt><dd>{Math.round(a.capacity_factor * 100)}%</dd>
          </dl>
          <Meter label="Detection confidence" value={a.detection_confidence} />
          <div className="mt-3 flex flex-wrap gap-1">
            {a.corroborating_sources.length === 0
              ? <span className="text-xs text-slate-500">No corroborating sources</span>
              : a.corroborating_sources.map((c) => <Badge key={c} tone="green">✓ {c}</Badge>)}
          </div>
          <p className="mt-3 text-xs text-slate-500">{a.reasoning}</p>
        </Card>

        {wo && (
          <Card title={<span className="flex items-center gap-2">Work order {wo.id} <SourceTag s={wo.reasoning_source} /></span>}
            actions={<Badge tone={wo.status === "closed" ? "green" : "blue"}>{human(wo.status)}</Badge>}>
            <div className="text-sm font-medium">{wo.asset_id}: {wo.probable_cause}</div>
            <div className="mt-1 text-sm text-slate-600">Team: {wo.recommended_team}</div>
            <div className="mt-3 rounded-lg bg-slate-50 p-3 text-sm">
              <div className="mb-1 text-xs font-medium uppercase text-slate-500">Repair window</div>
              <div>Likely back by <b>{hhmm(wo.repair_window_end_p50)}</b> ({mins(wo.repair_p50_min)})</div>
              <div className="text-slate-600">Worst case <b>{hhmm(wo.repair_window_end_p90)}</b> ({mins(wo.repair_p90_min)})</div>
            </div>
            <div className="mt-2"><Meter label="Estimate confidence" value={wo.confidence} /></div>
            {wo.parts.length > 0 && (
              <ul className="mt-2 list-inside list-disc text-xs text-slate-600">
                {wo.parts.map((p) => <li key={p}>{p}</li>)}
              </ul>
            )}
          </Card>
        )}
        {inc.location && <div className="text-xs text-slate-400">Location {inc.location}{inc.asset_id ? ` · asset ${inc.asset_id}` : ""}</div>}
      </div>
    </div>
  );
}

function DiffCard({ plan }: { plan: PlanVersion }) {
  const d = plan.diff_from_previous!;
  const labels: Record<string, string> = {
    services_affected: "services affected", services_cancelled: "cancelled", pax_affected: "travellers affected",
    pax_needing_reaccommodation: "need rebooking", crew_duty_breaches: "crew breaches", max_delay_min: "max delay (min)",
  };
  return (
    <div className="rounded-xl border border-sky-200 bg-sky-50 p-4">
      <div className="mb-2 font-medium text-sky-900">What changed in v{plan.version}</div>
      <div className="text-sm text-sky-900">
        Disruption now expected to end at <b>{hhmm(d.window_end.new)}</b> (was {hhmm(d.window_end.old)}).
        {d.recommended.changed
          ? <> Recommendation changed from <b>{d.recommended.old}</b> to <b>{d.recommended.new}</b>.</>
          : <> Recommendation unchanged: {d.recommended.new}.</>}
      </div>
      <div className="mt-2 flex flex-wrap gap-2">
        {Object.entries(d.impact_delta).filter(([, v]) => v !== 0).map(([k, v]) => (
          <Badge key={k} tone={v > 0 ? "red" : "green"}>{v > 0 ? "+" : ""}{v} {labels[k] ?? k}</Badge>
        ))}
        {d.new_services.length > 0 && <Badge tone="amber">newly affected: {d.new_services.join(", ")}</Badge>}
      </div>
    </div>
  );
}

function AuditTab({ id }: { id: string }) {
  const { data } = useResource(() => api.audit(id), [id], ["incident.", "plan.", "work_order."]);
  if (!data) return <Spinner />;
  return (
    <Card title="Audit trail (append-only)">
      <ol className="relative space-y-3 border-l border-slate-200 pl-5">
        {data.map((e, i) => (
          <li key={i} className="text-sm">
            <span className="absolute -left-1.5 mt-1.5 h-3 w-3 rounded-full border-2 border-white bg-slate-400" />
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono text-xs text-slate-500">{new Date(e.at).toISOString().slice(11, 19)}</span>
              <Badge tone={e.actor.startsWith("controller") ? "amber" : e.actor.startsWith("agent") ? "violet" : "slate"}>{e.actor}</Badge>
              <span className="font-medium">{human(e.action)}</span>
            </div>
            <AuditDetails d={e.details} />
          </li>
        ))}
      </ol>
    </Card>
  );
}

function AuditDetails({ d }: { d: Record<string, unknown> }) {
  const keys = ["reason", "option", "confidence", "recommended", "version", "plan_version", "excluded_actions", "note"]
    .filter((k) => d[k] !== undefined && d[k] !== null && !(Array.isArray(d[k]) && (d[k] as unknown[]).length === 0));
  if (!keys.length) return null;
  return (
    <div className="mt-0.5 text-xs text-slate-600">
      {keys.map((k) => <span key={k} className="mr-3">{human(k)}: {Array.isArray(d[k]) ? (d[k] as unknown[]).join(", ") : String(d[k])}</span>)}
    </div>
  );
}
