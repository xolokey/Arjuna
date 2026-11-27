import { useEffect, useState, type ReactNode } from "react";
import { api, type DecisionType } from "../api";
import { useAuth } from "../auth";
import { Badge, Button, ErrorBox, Icon, Meter, Modal, SourceTag, cx, eur, hhmm, human, mins, pct } from "../components/ui";
import type { Incident, PlanVersion, RecoveryOption } from "../types";

export default function OptionsTab({ inc, plan, isLatest, onDone }: {
  inc: Incident; plan: PlanVersion; isLatest: boolean; onDone: () => void;
}) {
  const canDecide = inc.state === "awaiting_approval" && isLatest;
  const [selected, setSelected] = useState(plan.recommended_option_id);
  const [excluded, setExcluded] = useState<Set<string>>(new Set());
  const [modal, setModal] = useState<null | "override" | "reject" | "request_reanalysis">(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => { setSelected(plan.recommended_option_id); setExcluded(new Set()); }, [plan.version, plan.recommended_option_id]);

  const opt = plan.options.find((o) => o.id === selected)!;
  const isOverride = selected !== plan.recommended_option_id;
  const controller = useAuth().user?.name ?? "Duty controller";   // the server records the session identity

  async function decide(type: DecisionType, why?: string) {
    setBusy(true); setError(null);
    try {
      await api.decide(inc.id, {
        type, controller, reason: why || undefined,
        option_id: type === "approve" || type === "override" ? selected : undefined,
        excluded_action_ids: type === "approve" || type === "override" ? [...excluded] : undefined,
      });
      setModal(null); setReason("");
      if (type === "approve" || type === "override") onDone();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  const cols = plan.options.length >= 4 ? "xl:grid-cols-4" : plan.options.length === 3 ? "xl:grid-cols-3" : "xl:grid-cols-2";

  return (
    <div className="space-y-4 pb-28">
      <div className="flex items-start gap-3 rounded-2xl bg-white px-4 py-3 text-sm shadow-card">
        <span className="mt-0.5 grid h-6 w-6 shrink-0 place-items-center rounded-full bg-[#34c759] text-white">
          <Icon name="check" className="h-3.5 w-3.5" />
        </span>
        <p className="leading-relaxed text-slate-800"><span className="font-semibold text-slate-900">Recommendation: </span>{plan.recommendation_rationale}</p>
      </div>
      {!canDecide && inc.state === "awaiting_approval" && !isLatest && (
        <p className="text-xs text-slate-500">Read-only: decisions apply to the latest plan version.</p>
      )}
      <div className={cx("grid gap-4 md:grid-cols-2", cols)}>
        {plan.options.map((o) => (
          <OptionCard key={o.id} o={o} recommended={o.id === plan.recommended_option_id}
            approved={inc.approved_option_id === o.id} selected={o.id === selected} canSelect={canDecide}
            onSelect={() => { setSelected(o.id); setExcluded(new Set()); }}
            excluded={o.id === selected ? excluded : new Set()}
            onToggle={(aid) => {
              if (!canDecide || o.id !== selected) return;
              const n = new Set(excluded);
              n.has(aid) ? n.delete(aid) : n.add(aid);
              setExcluded(n);
            }} />
        ))}
      </div>

      {canDecide && (
        <div className="material fixed inset-x-0 bottom-0 z-30 border-t border-black/[0.08]">
          <div className="flex w-full flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3 sm:px-6">
            <span aria-hidden="true" className={cx("hidden h-10 w-10 shrink-0 place-items-center rounded-lg text-sm font-bold text-white sm:grid",
              isOverride ? "bg-[#ff9500]" : "bg-[#34c759]")}>{opt.code}</span>
            <div className="min-w-0 flex-1 basis-64 text-sm">
              <div className="flex flex-wrap items-center gap-2 font-semibold text-slate-900">
                Selected: option {opt.code}, {opt.name}
                {isOverride && <Badge tone="amber" dot>override</Badge>}
              </div>
              <div className="mt-0.5 text-xs tabular-nums text-slate-500">
                {opt.actions.length - excluded.size} of {opt.actions.length} actions · {eur(opt.metrics.total_cost)} ·
                confidence {pct(opt.confidence.total)}
                {excluded.size > 0 && ` · ${excluded.size} action(s) excluded`}
              </div>
              <ErrorBox error={error} />
            </div>
            <Button variant="ghost" disabled={busy} onClick={() => setModal("request_reanalysis")}>Ask for re-analysis</Button>
            <Button variant="secondary" disabled={busy} onClick={() => setModal("reject")}>Reject</Button>
            {isOverride
              ? <Button variant="primary" disabled={busy} onClick={() => setModal("override")}>Override &amp; execute {opt.code}</Button>
              : <Button variant="success" disabled={busy} onClick={() => decide("approve")}>Approve &amp; execute {opt.code}</Button>}
          </div>
        </div>
      )}

      <Modal open={modal !== null} onClose={() => setModal(null)}
        title={modal === "override" ? `Override: execute option ${opt.code} instead of the recommendation`
          : modal === "reject" ? "Reject the plan" : "Request re-analysis"}>
        <p className="mb-2 text-sm text-slate-600">
          {modal === "request_reanalysis"
            ? "Your note goes to the planning agents, which produce a new plan version."
            : "A reason is required and is stored in the audit log."}
        </p>
        <label className="sr-only" htmlFor="decision-reason">{modal === "request_reanalysis" ? "Note" : "Reason"}</label>
        <textarea id="decision-reason" value={reason} onChange={(e) => setReason(e.target.value)} rows={3} autoFocus
          placeholder={modal === "request_reanalysis" ? "e.g. Prefer keeping travellers on our own network; partner desk is closed" : "Reason"}
          className="field mb-3 w-full resize-y" />
        <ErrorBox error={error} />
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setModal(null)}>Cancel</Button>
          <Button variant={modal === "reject" ? "danger" : "primary"} disabled={busy || (modal !== "request_reanalysis" && !reason.trim())}
            onClick={() => decide(modal!, reason.trim())}>
            {busy ? "Working…" : "Confirm"}
          </Button>
        </div>
      </Modal>
    </div>
  );
}

function OptionCard({ o, recommended, approved, selected, canSelect, onSelect, excluded, onToggle }: {
  o: RecoveryOption; recommended: boolean; approved: boolean; selected: boolean; canSelect: boolean;
  onSelect: () => void; excluded: Set<string>; onToggle: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const m = o.metrics;
  return (
    <article className={cx("relative flex flex-col overflow-hidden rounded-xl border bg-white shadow-card transition-shadow",
      approved ? "border-emerald-500 ring-2 ring-emerald-200"
        : selected && canSelect ? "border-brand-500 shadow-raised ring-2 ring-brand-200" : "border-slate-200/80 hover:shadow-raised")}>
      {recommended && <span aria-hidden="true" className="absolute inset-x-0 top-0 h-1 bg-emerald-500" />}
      <div className={cx("border-b border-slate-100 px-4 py-3", canSelect && "cursor-pointer")} onClick={canSelect && !selected ? onSelect : undefined}>
        <div className="flex items-start gap-3">
          <span className={cx("grid h-9 w-9 shrink-0 place-items-center rounded-lg font-bold text-white",
            recommended ? "bg-emerald-600" : "bg-slate-800")}>{o.code}</span>
          <div className="min-w-0 flex-1">
            <h3 className="font-semibold leading-tight tracking-tight text-slate-900">{o.name}</h3>
            <div className="mt-1.5 flex flex-wrap gap-1">
              {recommended && <Badge tone="green"><Icon name="check" className="h-3 w-3" />recommended</Badge>}
              {approved && <Badge tone="green" dot>approved</Badge>}
              {m.constraint_violations > 0 && <Badge tone="red">{m.constraint_violations} violations</Badge>}
              <Badge>score {o.utility.toFixed(0)}</Badge>
            </div>
          </div>
          {canSelect && (
            <input type="radio" checked={selected} onChange={onSelect} onClick={(e) => e.stopPropagation()}
              className="mt-1 h-4.5 w-4.5 cursor-pointer" aria-label={`Select option ${o.code}`} />
          )}
        </div>
      </div>

      <dl className="grid grid-cols-2 gap-x-4 gap-y-2.5 bg-slate-50 px-4 py-3 text-sm">
        <Metric label="Rebooked today" value={`${m.pax_reaccommodated.toLocaleString()} / ${m.pax_disrupted.toLocaleString()}`} />
        <Metric label="Stranded overnight" value={m.pax_unaccommodated.toLocaleString()} bad={m.pax_unaccommodated > 0} />
        <Metric label="Avg delay (all)" value={mins(m.avg_delay_incl_overnight_min)} />
        <Metric label="Avg delay (rebooked)" value={mins(m.avg_arrival_delay_min)} />
        <Metric label="Estimated cost" value={eur(m.total_cost)} />
        <Metric label="Priority protected" value={`${m.priority_pax_protected} / ${m.priority_pax_total}`}
          bad={m.priority_pax_protected < m.priority_pax_total} />
        <Metric label="Crew breaches covered" value={`${m.crew_breaches_resolved} / ${m.crew_breaches_total}`}
          bad={m.crew_breaches_resolved < m.crew_breaches_total} />
        <Metric label="Services cancelled" value={m.services_cancelled} />
      </dl>

      <div className="border-t border-slate-100 p-4">
        <div className="mb-3 flex items-baseline justify-between">
          <span className="text-sm font-semibold text-slate-700">Confidence</span>
          <span className={cx("text-3xl font-semibold tracking-tight tabular-nums",
            o.confidence.total >= 0.75 ? "text-emerald-600" : o.confidence.total >= 0.5 ? "text-amber-600" : "text-rose-600")}>
            {pct(o.confidence.total)}
          </span>
        </div>
        <div className="space-y-2">
          <Meter label="Detection (30%)" value={o.confidence.detection} />
          <Meter label="Feasibility (35%)" value={o.confidence.feasibility} />
          <Meter label="Estimate certainty (20%)" value={o.confidence.estimate_certainty} />
          <Meter label="Robustness (15%)" value={o.confidence.model_assessment} />
        </div>
      </div>

      <div className="space-y-3 border-t border-slate-100 p-4 text-sm">
        <ul className="space-y-1.5">
          {o.pros.map((p, i) => (
            <li key={`p${i}`} className="flex gap-2 text-slate-800">
              <span aria-label="Pro" className="mt-0.5 grid h-4 w-4 shrink-0 place-items-center rounded-full bg-emerald-100 text-[11px] font-bold leading-none text-emerald-700">+</span>{p}
            </li>
          ))}
          {o.cons.map((c, i) => (
            <li key={`c${i}`} className="flex gap-2 text-slate-800">
              <span aria-label="Con" className="mt-0.5 grid h-4 w-4 shrink-0 place-items-center rounded-full bg-rose-100 text-[11px] font-bold leading-none text-rose-700">−</span>{c}
            </li>
          ))}
        </ul>
        <div className="rounded-lg bg-slate-50 p-3 leading-relaxed text-slate-600 ring-1 ring-inset ring-slate-100">
          <div className="mb-1"><SourceTag s={o.explanation_source} /></div>
          {o.explanation}
        </div>
      </div>

      <div className="mt-auto border-t border-slate-100">
        <button type="button" onClick={() => setOpen(!open)} aria-expanded={open}
          className="flex w-full items-center justify-between px-4 py-2.5 text-sm font-medium text-slate-600 transition-colors hover:bg-slate-50 hover:text-slate-900">
          <span>{o.actions.length} actions{selected && excluded.size ? ` (${excluded.size} excluded)` : ""}</span>
          <svg aria-hidden="true" viewBox="0 0 20 20" fill="currentColor" className={cx("h-4 w-4 text-slate-400 transition-transform", open && "rotate-180")}>
            <path fillRule="evenodd" d="M5.23 7.21a.75.75 0 0 1 1.06.02L10 11.06l3.71-3.83a.75.75 0 1 1 1.08 1.04l-4.25 4.39a.75.75 0 0 1-1.08 0L5.21 8.27a.75.75 0 0 1 .02-1.06Z" clipRule="evenodd" />
          </svg>
        </button>
        {open && (
          <ul className="max-h-80 space-y-1.5 overflow-y-auto px-4 pb-4">
            {o.actions.map((a) => {
              const off = excluded.has(a.id);
              return (
                <li key={a.id}>
                  <label className={cx("flex gap-2 rounded-lg p-2 text-xs ring-1 ring-inset transition-colors",
                    off ? "bg-slate-100 text-slate-400 line-through ring-slate-200" : "bg-white ring-slate-200",
                    canSelect && selected && "cursor-pointer hover:ring-slate-300")}>
                  {canSelect && selected && (
                    <input type="checkbox" checked={!off} onChange={() => onToggle(a.id)} className="mt-0.5"
                      title="Untick to exclude this action from execution" />
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1">
                      <Badge tone="blue">{human(a.type)}</Badge>
                      <span className="text-slate-500">{human(a.assignee_role)}{a.station ? ` @ ${a.station}` : ""}</span>
                      {a.cost > 0 && <span className="ml-auto text-slate-500">{eur(a.cost)}</span>}
                    </div>
                    <div className="mt-0.5">{a.description}</div>
                    {typeof a.extra?.dep === "string" && <div className="text-slate-400">coach {hhmm(a.extra.dep as string)}→{hhmm(a.extra.arr as string)}</div>}
                  </div>
                  </label>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </article>
  );
}

function Metric({ label, value, bad }: { label: string; value: ReactNode; bad?: boolean }) {
  return (
    <div>
      <dt className="text-xs text-slate-500">{label}</dt>
      <dd className={cx("mt-0.5 font-semibold tabular-nums", bad ? "text-rose-600" : "text-slate-900")}>{value}</dd>
    </div>
  );
}
