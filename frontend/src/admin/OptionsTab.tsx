import { useEffect, useState } from "react";
import { api, type DecisionType } from "../api";
import { Badge, Button, ErrorBox, Meter, Modal, SourceTag, cx, eur, hhmm, human, mins, pct } from "../components/ui";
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
  const controller = localStorage.getItem("controller") ?? "Duty controller";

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
      <div className="rounded-lg bg-white px-4 py-3 text-sm shadow-sm ring-1 ring-slate-200">
        <span className="font-medium">Recommendation: </span>{plan.recommendation_rationale}
      </div>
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
        <div className="fixed inset-x-0 bottom-0 z-30 border-t border-slate-200 bg-white/95 backdrop-blur">
          <div className="mx-auto flex max-w-[1500px] flex-wrap items-center gap-3 px-4 py-3">
            <div className="min-w-0 flex-1 text-sm">
              <div className="font-medium">
                Selected: option {opt.code}, {opt.name}
                {isOverride && <Badge tone="amber">override</Badge>}
              </div>
              <div className="text-xs text-slate-500">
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
        <textarea value={reason} onChange={(e) => setReason(e.target.value)} rows={3} autoFocus
          placeholder={modal === "request_reanalysis" ? "e.g. Prefer keeping travellers on our own network; partner desk is closed" : "Reason"}
          className="w-full rounded-lg border border-slate-300 p-2 text-sm" />
        <ErrorBox error={error} />
        <div className="mt-3 flex justify-end gap-2">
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
    <div className={cx("flex flex-col rounded-xl border bg-white shadow-sm transition",
      selected && canSelect ? "border-indigo-500 ring-2 ring-indigo-200" : "border-slate-200",
      approved && "border-emerald-500 ring-2 ring-emerald-200")}>
      <div className="border-b border-slate-100 p-4">
        <div className="flex items-start gap-2">
          <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-slate-900 font-bold text-white">{o.code}</span>
          <div className="min-w-0 flex-1">
            <div className="font-semibold leading-tight">{o.name}</div>
            <div className="mt-1 flex flex-wrap gap-1">
              {recommended && <Badge tone="green">recommended</Badge>}
              {approved && <Badge tone="green">approved</Badge>}
              {m.constraint_violations > 0 && <Badge tone="red">{m.constraint_violations} violations</Badge>}
              <Badge>score {o.utility.toFixed(0)}</Badge>
            </div>
          </div>
          {canSelect && (
            <input type="radio" checked={selected} onChange={onSelect} className="mt-1 h-4 w-4 accent-indigo-600" aria-label={`Select option ${o.code}`} />
          )}
        </div>
      </div>

      <div className="grid grid-cols-2 gap-x-4 gap-y-2 p-4 text-sm">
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
      </div>

      <div className="border-t border-slate-100 p-4">
        <div className="mb-2 flex items-baseline justify-between">
          <span className="text-sm font-medium">Confidence</span>
          <span className="text-2xl font-semibold">{pct(o.confidence.total)}</span>
        </div>
        <div className="space-y-1">
          <Meter label="Detection (30%)" value={o.confidence.detection} />
          <Meter label="Feasibility (35%)" value={o.confidence.feasibility} />
          <Meter label="Estimate certainty (20%)" value={o.confidence.estimate_certainty} />
          <Meter label="Robustness (15%)" value={o.confidence.model_assessment} />
        </div>
      </div>

      <div className="space-y-2 border-t border-slate-100 p-4 text-sm">
        <ul className="space-y-1">
          {o.pros.map((p, i) => <li key={i} className="flex gap-2 text-emerald-700"><span>+</span>{p}</li>)}
          {o.cons.map((c, i) => <li key={i} className="flex gap-2 text-rose-700"><span>−</span>{c}</li>)}
        </ul>
        <p className="text-slate-600"><SourceTag s={o.explanation_source} /> {o.explanation}</p>
      </div>

      <div className="mt-auto border-t border-slate-100">
        <button onClick={() => setOpen(!open)} className="flex w-full items-center justify-between px-4 py-2 text-sm text-slate-600 hover:bg-slate-50">
          <span>{o.actions.length} actions{selected && excluded.size ? ` (${excluded.size} excluded)` : ""}</span>
          <span>{open ? "▲" : "▼"}</span>
        </button>
        {open && (
          <ul className="max-h-80 space-y-1 overflow-y-auto px-4 pb-4">
            {o.actions.map((a) => {
              const off = excluded.has(a.id);
              return (
                <li key={a.id} className={cx("flex gap-2 rounded-md p-1.5 text-xs", off ? "bg-slate-100 text-slate-400 line-through" : "bg-slate-50")}>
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
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}

function Metric({ label, value, bad }: { label: string; value: React.ReactNode; bad?: boolean }) {
  return (
    <div>
      <div className="text-[11px] uppercase tracking-wide text-slate-500">{label}</div>
      <div className={cx("font-semibold", bad && "text-rose-600")}>{value}</div>
    </div>
  );
}
