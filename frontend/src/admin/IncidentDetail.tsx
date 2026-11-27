import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api";
import { useResource } from "../live";
import {
  Badge, Card, ErrorBox, Icon, Meter, SeverityBadge, SourceTag, Spinner, Stat, StateBadge, Tabs, cx, hhmm, human, mins,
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
      <Link to="/admin" className="-mb-1 inline-flex items-center gap-1 text-sm font-medium text-slate-500 transition-colors hover:text-slate-900">
        <span aria-hidden="true">←</span> Incidents
      </Link>
      <header className="relative overflow-hidden rounded-2xl bg-white px-4 py-3.5 shadow-card sm:px-5">
        <span aria-hidden="true" className={cx("absolute inset-y-0 left-0 w-1", SEV_STRIPE[inc.severity])} />
        <div className="flex flex-wrap items-start gap-4">
          <div className="min-w-0 flex-1 basis-80">
            <div className="flex flex-wrap items-center gap-2">
              <SeverityBadge s={inc.severity} />
              <h1 className="text-2xl font-bold tracking-tight text-slate-900 sm:text-[28px]">{inc.title}</h1>
            </div>
            <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
              <StateBadge s={inc.state} />
              {inc.escalated && <Badge tone="red" dot>escalated: decision overdue</Badge>}
              {inc.replan_pending && <Badge tone="blue">new plan replaces the one being executed</Badge>}
              {plan?.ai_status === "pending" && (
                <Badge tone="violet">
                  <span aria-hidden="true" className="h-3 w-3 animate-spin rounded-full border-2 border-violet-300 border-t-violet-600" />
                  AI reviewing…
                </Badge>
              )}
              {plan?.ai_status === "done" && <Badge tone="violet"><Icon name="sparkle" className="h-3 w-3" />AI reviewed</Badge>}
              {plan?.ai_status === "partial" && <Badge tone="slate">AI review partial: some parts use rules</Badge>}
            </div>
            <div className="mt-1.5 flex flex-wrap items-center gap-x-2 text-xs text-slate-500">
              <span className="font-mono">{inc.id}</span>
              <span aria-hidden="true">·</span><span>opened {hhmm(inc.created_at)} UTC</span>
              <span aria-hidden="true">·</span><span>{inc.event_ids.length} feed events</span>
              {inc.approved_option_id && <><span aria-hidden="true">·</span>
                <span>executing <span className="font-medium text-slate-700">{inc.approved_option_id}</span> (v{inc.approved_plan_version})</span></>}
            </div>
          </div>
          {inc.plans.length > 1 && (
            <div className="flex flex-col items-start gap-1.5 sm:items-end">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">Plan version</span>
              <div className="inline-flex rounded-lg bg-slate-100 p-0.5 ring-1 ring-inset ring-slate-200">
                {inc.plans.map((p) => {
                  const active = p.version === plan?.version;
                  return (
                    <button key={p.version} type="button" onClick={() => setVersion(p.version)} aria-current={active ? "true" : undefined}
                      className={cx("rounded-md px-3 py-1 text-sm font-medium tabular-nums transition-colors",
                        active ? "bg-white text-slate-900 shadow-sm ring-1 ring-slate-200" : "text-slate-500 hover:text-slate-800")}>
                      v{p.version}
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      </header>

      {inc.state === "watch" && (
        <div className="flex items-start gap-3 rounded-xl border border-violet-200 bg-violet-50 p-4 text-sm text-violet-900">
          <Icon name="info" className="mt-0.5 h-5 w-5 text-violet-500" />
          <p>
            Signal detected, but confidence is below the threshold. The system is waiting for a second source
            (live service delays, another weather provider or telemetry) before it raises a plan. If nothing
            confirms it, it is dismissed automatically.
          </p>
        </div>
      )}

      {plan && (
        <>
          {!isLatest && (
            <div role="status" className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">
              <Icon name="alert" className="mt-0.5 text-amber-600" />
              <span>You are viewing an older plan (v{plan.version}). Decisions apply to the latest version only.</span>
            </div>
          )}
          <Tabs<Tab> value={current} onChange={setTab} tabs={[
            { id: "situation", label: "Situation" },
            { id: "impact", label: `Impact (${plan.impact.summary.pax_affected.toLocaleString()} travellers)` },
            { id: "options", label: `Recovery options (${plan.options.length})` },
            { id: "execution", label: "Execution" },
            { id: "audit", label: "Audit trail" },
          ]} />
          <div key={current} className="animate-fade-in">
            {current === "situation" && <Situation inc={inc} plan={plan} />}
            {current === "impact" && <ImpactTab incidentId={inc.id} plan={plan} />}
            {current === "options" && <OptionsTab inc={inc} plan={plan} isLatest={isLatest} onDone={() => setTab("execution")} />}
            {current === "execution" && <ExecutionTab inc={inc} />}
            {current === "audit" && <AuditTab id={inc.id} />}
          </div>
        </>
      )}
      {!plan && <AuditTab id={inc.id} />}
    </div>
  );
}

const SEV_STRIPE = { P1: "bg-rose-500", P2: "bg-orange-500", P3: "bg-amber-400", P4: "bg-slate-300" };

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
          <div key={i} role="note" className="flex items-start gap-3 rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-900">
            <Icon name="alert" className="mt-0.5 h-5 w-5 text-amber-600" />
            <p><span className="font-semibold">AI advisory (not applied automatically): </span>{n}</p>
          </div>
        ))}
        {plan.diff_from_previous && <DiffCard plan={plan} />}
        <Card title={<span className="flex items-center gap-2">Situation summary <SourceTag s={plan.impact.narrative_source} /></span>}>
          <p className="text-[15px] leading-relaxed text-slate-800">{plan.impact.narrative}</p>
          {plan.impact.key_risks.length > 0 && (
            <div className="mt-4 rounded-lg bg-rose-50/60 p-3 ring-1 ring-inset ring-rose-100">
              <div className="mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-rose-700">Key risks</div>
              <ul className="space-y-1.5">
                {plan.impact.key_risks.map((r, i) => (
                  <li key={i} className="flex gap-2 text-sm text-slate-800">
                    <Icon name="alert" className="mt-0.5 h-3.5 w-3.5 text-rose-500" />{r}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </Card>
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          <Stat icon="train" label="Services affected" value={s.services_affected} sub={`${s.direct} direct · ${s.knock_on} knock-on`} />
          <Stat icon="alert" label="Cancelled" value={s.services_cancelled} tone={s.services_cancelled ? "red" : undefined} sub={`max delay ${mins(s.max_delay_min)}`} />
          <Stat icon="users" label="Need rebooking" value={s.pax_needing_reaccommodation.toLocaleString()} sub={`${s.pax_missed_connection} missed connections`} />
          <Stat icon="clock" label="Crew breaches" value={s.crew_duty_breaches} tone={s.crew_duty_breaches ? "amber" : undefined} sub={`${s.crew_pairings_affected} pairings affected`} />
        </div>
        {rec && (
          <Card title="Recommendation" className="border-emerald-200">
            <div className="flex items-start gap-3">
              <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-emerald-600 text-sm font-bold text-white">{rec.code}</span>
              <div className="min-w-0">
                <div className="font-semibold text-slate-900">Option {rec.code}: {rec.name}</div>
                <p className="mt-1 text-sm leading-relaxed text-slate-600">{plan.recommendation_rationale}</p>
                {plan.controller_note && (
                  <p className="mt-3 border-l-2 border-amber-300 pl-3 text-sm italic text-slate-600">Controller note: “{plan.controller_note}”</p>
                )}
              </div>
            </div>
          </Card>
        )}
      </div>

      <div className="space-y-4">
        <Card title={<span className="flex items-center gap-2">Detection <SourceTag s={a.reasoning_source} /></span>}>
          <dl className="mb-4 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-sm">
            <dt className="text-slate-500">Type</dt><dd className="font-medium capitalize text-slate-800">{human(a.disruption_type)}</dd>
            <dt className="text-slate-500">Where</dt><dd className="font-medium text-slate-800">{a.segment ? `${a.segment} (${a.location})` : a.location}</dd>
            <dt className="text-slate-500">Window</dt><dd className="font-medium tabular-nums text-slate-800">{hhmm(a.window_start)}–{hhmm(a.window_end)} UTC</dd>
            <dt className="text-slate-500">Capacity</dt><dd className="font-medium tabular-nums text-slate-800">{Math.round(a.capacity_factor * 100)}%</dd>
          </dl>
          <Meter label="Detection confidence" value={a.detection_confidence} />
          <div className="mt-3 flex flex-wrap gap-1">
            {a.corroborating_sources.length === 0
              ? <span className="text-xs text-slate-500">No corroborating sources</span>
              : a.corroborating_sources.map((c) => <Badge key={c} tone="green"><Icon name="check" className="h-3 w-3" />{c}</Badge>)}
          </div>
          <p className="mt-3 border-t border-slate-100 pt-3 text-xs leading-relaxed text-slate-500">{a.reasoning}</p>
        </Card>

        {wo && (
          <Card title={<span className="flex items-center gap-2">Work order {wo.id} <SourceTag s={wo.reasoning_source} /></span>}
            actions={<Badge tone={wo.status === "closed" ? "green" : "blue"}>{human(wo.status)}</Badge>}>
            <div className="text-sm font-medium">{wo.asset_id}: {wo.probable_cause}</div>
            <div className="mt-1 text-sm text-slate-600">Team: {wo.recommended_team}</div>
            <div className="mt-3 grid grid-cols-2 gap-2 text-sm">
              <div className="rounded-lg bg-emerald-50 p-3 ring-1 ring-inset ring-emerald-100">
                <div className="text-[11px] font-semibold uppercase tracking-wider text-emerald-700">Likely back by</div>
                <div className="mt-0.5 text-lg font-semibold tabular-nums text-slate-900">{hhmm(wo.repair_window_end_p50)}</div>
                <div className="text-xs text-slate-500">{mins(wo.repair_p50_min)} · p50</div>
              </div>
              <div className="rounded-lg bg-slate-50 p-3 ring-1 ring-inset ring-slate-200">
                <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">Worst case</div>
                <div className="mt-0.5 text-lg font-semibold tabular-nums text-slate-900">{hhmm(wo.repair_window_end_p90)}</div>
                <div className="text-xs text-slate-500">{mins(wo.repair_p90_min)} · p90</div>
              </div>
            </div>
            <div className="mt-2"><Meter label="Estimate confidence" value={wo.confidence} /></div>
            {wo.parts.some((p) => !p.startsWith("CHECK: ")) && (
              <div className="mt-3">
                <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-slate-500">Parts</div>
                <ul className="space-y-0.5 text-xs text-slate-700">
                  {wo.parts.filter((p) => !p.startsWith("CHECK: ")).map((p) => (
                    <li key={p} className="flex gap-2"><span aria-hidden="true" className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-slate-400" />{p}</li>
                  ))}
                </ul>
              </div>
            )}
            {wo.parts.some((p) => p.startsWith("CHECK: ")) && (
              <div className="mt-3">
                <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-slate-500">Diagnostic checks</div>
                <ul className="space-y-1 text-xs leading-relaxed text-slate-700">
                  {wo.parts.filter((p) => p.startsWith("CHECK: ")).map((p) => (
                    <li key={p} className="flex gap-2"><Icon name="check" className="mt-0.5 h-3 w-3 text-slate-400" />{p.slice(7)}</li>
                  ))}
                </ul>
              </div>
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
    <div className="rounded-xl border border-sky-200 bg-gradient-to-br from-sky-50 to-white p-4 shadow-card">
      <div className="mb-2 flex items-center gap-2 font-semibold text-sky-900">
        <Icon name="info" className="text-sky-600" />What changed in v{plan.version}
      </div>
      <div className="text-sm leading-relaxed text-sky-950">
        Disruption now expected to end at <b>{hhmm(d.window_end.new)}</b> (was {hhmm(d.window_end.old)}).
        {d.recommended.changed
          ? <> Recommendation changed from <b>{d.recommended.old}</b> to <b>{d.recommended.new}</b>.</>
          : <> Recommendation unchanged: {d.recommended.new}.</>}
      </div>
      <div className="mt-3 flex flex-wrap gap-1.5">
        {Object.entries(d.impact_delta).filter(([, v]) => v !== 0).map(([k, v]) => (
          <Badge key={k} tone={v > 0 ? "red" : "green"}>{v > 0 ? "+" : ""}{v} {labels[k] ?? k}</Badge>
        ))}
        {d.new_services.length > 0 && <Badge tone="amber">newly affected: {d.new_services.join(", ")}</Badge>}
      </div>
    </div>
  );
}

const ACTOR_TONE = (actor: string) => actor.startsWith("controller") ? "amber" : actor.startsWith("agent") ? "violet" : "slate";
const ACTOR_DOT = { amber: "bg-amber-500 ring-amber-100", violet: "bg-violet-500 ring-violet-100", slate: "bg-slate-400 ring-slate-100" } as const;

function AuditTab({ id }: { id: string }) {
  const { data } = useResource(() => api.audit(id), [id], ["incident.", "plan.", "work_order."]);
  if (!data) return <Spinner />;
  return (
    <Card title="Audit trail (append-only)" actions={<span className="text-xs text-slate-500">{data.length} entries · UTC</span>}>
      <ol className="relative ml-1">
        <span aria-hidden="true" className="absolute bottom-2 left-[5px] top-2 w-px bg-slate-200" />
        {data.map((e, i) => {
          const tone = ACTOR_TONE(e.actor);
          return (
            <li key={i} className="relative pb-4 pl-7 text-sm last:pb-0">
              <span aria-hidden="true" className={cx("absolute left-0 top-1.5 h-[11px] w-[11px] rounded-full ring-4", ACTOR_DOT[tone])} />
              <div className="flex flex-wrap items-center gap-2">
                <time className="font-mono text-xs tabular-nums text-slate-500">{new Date(e.at).toISOString().slice(11, 19)}</time>
                <span className="font-medium text-slate-900">{human(e.action)}</span>
                <Badge tone={tone}>{e.actor}</Badge>
              </div>
              <AuditDetails d={e.details} />
            </li>
          );
        })}
      </ol>
    </Card>
  );
}

function AuditDetails({ d }: { d: Record<string, unknown> }) {
  const keys = ["reason", "option", "confidence", "recommended", "version", "plan_version", "excluded_actions", "note"]
    .filter((k) => d[k] !== undefined && d[k] !== null && !(Array.isArray(d[k]) && (d[k] as unknown[]).length === 0));
  if (!keys.length) return null;
  return (
    <div className="mt-1 flex flex-wrap gap-x-4 gap-y-0.5 text-xs text-slate-600">
      {keys.map((k) => (
        <span key={k}><span className="text-slate-400">{human(k)}:</span> {Array.isArray(d[k]) ? (d[k] as unknown[]).join(", ") : String(d[k])}</span>
      ))}
    </div>
  );
}
