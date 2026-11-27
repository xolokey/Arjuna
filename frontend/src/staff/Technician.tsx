import { useState } from "react";
import { api } from "../api";
import { useResource } from "../live";
import { Shell } from "../components/Shell";
import { Badge, Button, Card, Empty, ErrorBox, Meter, Modal, SeverityBadge, SourceTag, Spinner, hhmm, human, mins } from "../components/ui";
import type { WorkOrder } from "../types";

export default function Technician() {
  const wos = useResource(() => api.workOrders(), [], ["work_order.", "incident."]);
  const [showClosed, setShowClosed] = useState(false);
  const list = (wos.data ?? []).filter((w) => showClosed || w.status !== "closed")
    .sort((a, b) => a.priority.localeCompare(b.priority));

  return (
    <Shell panel="Technician" accent="bg-emerald-600" who="Field technician"
      nav={[{ to: "/staff?role=maintenance_control&station=LON", label: "Task queue" }, { to: "/staff/technician", label: "Work orders" }]}>
      <div className="mx-auto max-w-3xl space-y-4">
        <div className="flex items-center">
          <h1 className="text-lg font-semibold">Work orders</h1>
          <label className="ml-auto flex items-center gap-1 text-sm text-slate-600">
            <input type="checkbox" checked={showClosed} onChange={(e) => setShowClosed(e.target.checked)} /> Show closed
          </label>
        </div>
        <ErrorBox error={wos.error} />
        {wos.loading && !wos.data ? <Spinner /> : list.length === 0
          ? <Empty>No open work orders. They are created automatically when an asset fault is detected.</Empty>
          : <ul className="space-y-3">{list.map((w) => <WorkOrderCard key={w.id} w={w} />)}</ul>}
      </div>
    </Shell>
  );
}

function WorkOrderCard({ w }: { w: WorkOrder }) {
  const [modal, setModal] = useState(false);
  const [eta, setEta] = useState(180);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const act = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true); setError(null);
    try { await fn(); setMsg(ok); setModal(false); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  };
  const checks = w.parts.filter((p) => p.startsWith("CHECK: ")).map((p) => p.slice(7));
  const parts = w.parts.filter((p) => !p.startsWith("CHECK: "));

  return (
    <li>
      <Card title={<span className="flex items-center gap-2"><SeverityBadge s={w.priority} /> {w.id} · {w.asset_id} <SourceTag s={w.reasoning_source} /></span>}
        actions={<Badge tone={w.status === "closed" ? "green" : w.status === "in_progress" ? "blue" : "amber"}>{human(w.status)}</Badge>}>
        <div className="font-medium">{w.probable_cause}</div>
        <div className="text-sm text-slate-600">Fault code {w.fault_code} · team: {w.recommended_team}</div>
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          <div className="rounded-lg bg-slate-50 p-3 text-sm">
            <div className="text-xs font-medium uppercase text-slate-500">Repair window</div>
            <div>Started {hhmm(w.repair_window_start)} UTC</div>
            <div>Expected back <b>{hhmm(w.repair_window_end_p50)}</b> ({mins(w.repair_p50_min)})</div>
            <div className="text-slate-600">Worst case {hhmm(w.repair_window_end_p90)} ({mins(w.repair_p90_min)})</div>
            <div className="mt-2"><Meter label="Estimate confidence" value={w.confidence} /></div>
          </div>
          <div className="text-sm">
            {parts.length > 0 && <><div className="text-xs font-medium uppercase text-slate-500">Parts</div>
              <ul className="mb-2 list-inside list-disc">{parts.map((p) => <li key={p}>{p}</li>)}</ul></>}
            {checks.length > 0 && <><div className="text-xs font-medium uppercase text-slate-500">Diagnostic checks</div>
              <ul className="list-inside list-disc">{checks.map((p) => <li key={p}>{p}</li>)}</ul></>}
          </div>
        </div>
        {msg && <div className="mt-3 rounded-lg bg-emerald-50 px-3 py-2 text-sm text-emerald-800">{msg}</div>}
        <ErrorBox error={error} />
        {w.status !== "closed" && (
          <div className="mt-3 flex flex-wrap gap-2">
            {w.status !== "in_progress" && (
              <Button size="sm" variant="secondary" disabled={busy} onClick={() => act(() => api.startWorkOrder(w.id), "Marked as in progress.")}>Start work</Button>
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
        <label className="text-sm">Back in service in (minutes, simulation clock)</label>
        <input type="number" min={15} max={1440} step={15} value={eta} onChange={(e) => setEta(Number(e.target.value))}
          className="mb-3 mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" />
        <label className="text-sm">What did you find?</label>
        <textarea rows={2} value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. Damaged cable, replacement needed"
          className="mt-1 w-full rounded-lg border border-slate-300 p-2 text-sm" />
        <ErrorBox error={error} />
        <div className="mt-3 flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setModal(false)}>Cancel</Button>
          <Button disabled={busy || eta <= 0} onClick={() => act(() => api.repairUpdate(w.id, eta, note || undefined), "Estimate sent. Re-planning if needed.")}>Send update</Button>
        </div>
      </Modal>
    </li>
  );
}
