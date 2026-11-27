import { useState } from "react";
import { api } from "../api";
import { useLiveEvent, useResource } from "../live";
import { Shell } from "../components/Shell";
import { Badge, Button, Card, Empty, ErrorBox, Icon, Meter, Modal, SeverityBadge, SourceTag, Spinner, cx, hhmm, human, mins } from "../components/ui";
import { NotificationBanners, NotificationBell, scrollToId, useFresh, useNotifications } from "../components/notify";
import type { WorkOrder } from "../types";

export default function Technician() {
  const wos = useResource(() => api.workOrders(), [], ["work_order.", "incident."]);
  const [showClosed, setShowClosed] = useState(false);
  const notify = useNotifications("technician");
  const { fresh, mark } = useFresh(8000);
  // Auto-notify the field team when a new fault creates a work order for them.
  useLiveEvent(["work_order.created"], (m) => {
    const w = m.data as WorkOrder;
    mark(w.id);
    notify.push({ id: `wo-${w.id}`, tone: w.priority === "P1" ? "critical" : "warning",
      title: `New work order · ${w.priority}: ${w.asset_id}`, body: w.probable_cause,
      action: { label: "Open work order", run: () => scrollToId(`wo-${w.id}`) } });
  });
  const list = (wos.data ?? []).filter((w) => showClosed || w.status !== "closed")
    .sort((a, b) => a.priority.localeCompare(b.priority));

  return (
    <Shell panel="Technician" accent="bg-emerald-600" who="Field technician" actions={<NotificationBell ctl={notify} />}
      nav={[{ to: "/staff?role=maintenance_control&station=LON", label: "Task queue", end: true }, { to: "/staff/technician", label: "Work orders" }]}>
      <NotificationBanners ctl={notify} />
      <div className="mx-auto max-w-5xl space-y-5">
        <div className="flex flex-wrap items-end gap-3">
          <div>
            <h1 className="text-[28px] font-bold leading-tight tracking-tight text-slate-900 sm:text-[34px]">Work orders</h1>
            <p className="text-sm text-slate-500">Highest priority first. Your updates feed straight back to the control room.</p>
          </div>
          <label className="ml-auto flex cursor-pointer items-center gap-2 text-sm text-slate-600">
            <input type="checkbox" checked={showClosed} onChange={(e) => setShowClosed(e.target.checked)} /> Show closed
          </label>
        </div>
        <ErrorBox error={wos.error} />
        {wos.loading && !wos.data ? <Spinner /> : list.length === 0
          ? <Empty>No open work orders. They are created automatically when an asset fault is detected.</Empty>
          : <ul className="space-y-3">{list.map((w) => <WorkOrderCard key={w.id} w={w} fresh={fresh.has(w.id)} />)}</ul>}
      </div>
    </Shell>
  );
}

function WorkOrderCard({ w, fresh }: { w: WorkOrder; fresh?: boolean }) {
  const [modal, setModal] = useState(false);
  const [eta, setEta] = useState(180);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [started, setStarted] = useState(false);    // optimistic "in progress" until the live refresh lands
  const status = started && w.status !== "closed" ? "in_progress" : w.status;
  const [msg, setMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const act = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true); setError(null);
    try { await fn(); setMsg(ok); setModal(false); return true; }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); return false; }
    finally { setBusy(false); }
  };
  const checks = w.parts.filter((p) => p.startsWith("CHECK: ")).map((p) => p.slice(7));
  const parts = w.parts.filter((p) => !p.startsWith("CHECK: "));

  return (
    <li id={`wo-${w.id}`} className="scroll-mt-24">
      <Card className={cx(w.status === "closed" && "opacity-70", fresh && "animate-fresh ring-2 ring-brand-500")}
        title={<span className="flex flex-wrap items-center gap-2"><SeverityBadge s={w.priority} /><span className="font-mono text-xs">{w.id}</span><span className="text-slate-300">·</span>{w.asset_id} <SourceTag s={w.reasoning_source} /></span>}
        actions={<Badge tone={status === "closed" ? "green" : status === "in_progress" ? "blue" : "amber"}>{human(status)}</Badge>}>
        <div className="font-semibold text-slate-900">{w.probable_cause}</div>
        <div className="mt-0.5 text-sm text-slate-600">
          Fault code <span className="font-mono text-xs font-medium text-slate-800">{w.fault_code}</span> · team: {w.recommended_team}
        </div>
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          <div className="self-start rounded-xl bg-slate-50 p-3 text-sm ring-1 ring-inset ring-slate-200/70">
            <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">Repair window</div>
            <div className="mt-1 text-xs text-slate-500">Started {hhmm(w.repair_window_start)} UTC</div>
            <div className="mt-2 grid grid-cols-2 gap-2">
              <div>
                <div className="text-xs text-slate-500">Expected back</div>
                <div className="text-lg font-semibold tabular-nums text-slate-900">{hhmm(w.repair_window_end_p50)}</div>
                <div className="text-xs text-slate-500">{mins(w.repair_p50_min)}</div>
              </div>
              <div>
                <div className="text-xs text-slate-500">Worst case</div>
                <div className="text-lg font-semibold tabular-nums text-slate-600">{hhmm(w.repair_window_end_p90)}</div>
                <div className="text-xs text-slate-500">{mins(w.repair_p90_min)}</div>
              </div>
            </div>
            <div className="mt-3"><Meter label="Estimate confidence" value={w.confidence} /></div>
          </div>
          <div className="space-y-3 text-sm">
            {parts.length > 0 && <div>
              <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-slate-500">Parts</div>
              <ul className="space-y-1">{parts.map((p) => <li key={p} className="flex gap-2"><span aria-hidden="true" className="mt-2 h-1 w-1 shrink-0 rounded-full bg-slate-400" />{p}</li>)}</ul>
            </div>}
            {checks.length > 0 && <div>
              <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-slate-500">Diagnostic checks</div>
              <ul className="space-y-1">{checks.map((p) => <li key={p} className="flex gap-2"><Icon name="check" className="mt-0.5 h-3.5 w-3.5 text-slate-400" />{p}</li>)}</ul>
            </div>}
          </div>
        </div>
        {msg && (
          <div role="status" className="mt-4 flex animate-pop-in items-center gap-2 rounded-lg bg-emerald-50 px-3 py-2 text-sm text-emerald-800 ring-1 ring-inset ring-emerald-200">
            <Icon name="check" className="text-emerald-600" />{msg}
          </div>
        )}
        <ErrorBox error={error} />
        {w.status !== "closed" && (
          <div className="mt-4 flex flex-wrap gap-2 border-t border-slate-100 pt-4">
            {status !== "in_progress" && (
              <Button size="sm" variant="secondary" disabled={busy} onClick={() => { setStarted(true); act(() => api.startWorkOrder(w.id), "Marked as in progress.").then((ok) => { if (!ok) setStarted(false); }); }}>Start work</Button>
            )}
            <Button size="sm" disabled={busy} onClick={() => setModal(true)}>Report new repair estimate</Button>
            <Button size="sm" variant="success" disabled={busy}
              onClick={() => act(() => api.restore(w.id), "Asset reported back in service. The controller has been notified.")}>
              Asset restored
            </Button>
          </div>
        )}
      </Card>

      <Modal open={modal} onClose={() => setModal(false)} title={`New repair estimate for ${w.asset_id}`}>
        <p className="mb-3 text-sm text-slate-600">
          This goes to the orchestrator as a field-team update. If it changes the picture, the system re-plans and the controller gets a new version to approve.
        </p>
        <label htmlFor={`eta-${w.id}`} className="text-sm font-medium text-slate-700">Back in service in <span className="font-normal text-slate-500">(minutes, simulation clock)</span></label>
        <div className="mb-4 mt-1.5 flex items-center gap-3">
          <input id={`eta-${w.id}`} type="number" min={15} max={1440} step={15} value={eta} onChange={(e) => setEta(Number(e.target.value))}
            className="field w-32 tabular-nums" />
          <span className="text-sm text-slate-500">≈ {mins(eta)}</span>
        </div>
        <label htmlFor={`note-${w.id}`} className="text-sm font-medium text-slate-700">What did you find?</label>
        <textarea id={`note-${w.id}`} rows={2} value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. Damaged cable, replacement needed"
          className="field mb-3 mt-1.5 w-full resize-y" />
        <ErrorBox error={error} />
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setModal(false)}>Cancel</Button>
          <Button disabled={busy || eta <= 0} onClick={() => act(() => api.repairUpdate(w.id, eta, note || undefined), "Estimate sent. Re-planning if needed.")}>Send update</Button>
        </div>
      </Modal>
    </li>
  );
}
