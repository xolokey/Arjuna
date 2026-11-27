import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../api";
import { useLiveEvent, useResource } from "../live";
import { Shell } from "../components/Shell";
import { Badge, Button, Card, Empty, ErrorBox, SeverityBadge, Spinner, cx, hhmm, human } from "../components/ui";
import type { Task } from "../types";
import { taskTone } from "../admin/ExecutionTab";

export default function StaffQueue() {
  const [params, setParams] = useSearchParams();
  const role = params.get("role") ?? "customer_service";
  const station = params.get("station") ?? "LON";
  const roles = useResource(() => api.staffRoles(), []);
  const tasks = useResource(() => api.tasks({ role, station }), [role, station], ["task.", "plan.executed"]);
  const [showDone, setShowDone] = useState(false);
  const [flash, setFlash] = useState<string | null>(null);

  useLiveEvent(["task.sent"], (m) => {
    if (m.data.role === role && (m.data.station ?? "") === station) {
      setFlash(`New task: ${String(m.data.detail).slice(0, 90)}`);
      window.setTimeout(() => setFlash(null), 6000);
    }
  });

  const label = roles.data?.roles.find((r) => r.id === role)?.label ?? human(role);
  const list = (tasks.data ?? []).filter((t) => showDone || t.status !== "done");
  const open = (tasks.data ?? []).filter((t) => ["sent", "escalated"].includes(t.status)).length;

  return (
    <Shell panel="Staff" accent="bg-emerald-600" who={`${label} · ${station}`}
      nav={[{ to: `/staff?role=${role}&station=${station}`, label: "My tasks" }, { to: "/staff/technician", label: "Technician" }]}>
      <div className="mx-auto max-w-3xl space-y-4">
        <div className="flex flex-wrap items-center gap-2">
          <select value={role} onChange={(e) => setParams({ role: e.target.value, station })}
            className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm">
            {roles.data?.roles.map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}
          </select>
          <select value={station} onChange={(e) => setParams({ role, station: e.target.value })}
            className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm">
            {roles.data?.stations.map((s) => <option key={s.code} value={s.code}>{s.code} · {s.name}</option>)}
          </select>
          <label className="ml-auto flex items-center gap-1 text-sm text-slate-600">
            <input type="checkbox" checked={showDone} onChange={(e) => setShowDone(e.target.checked)} /> Show completed
          </label>
        </div>

        {flash && <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">{flash}</div>}
        <ErrorBox error={tasks.error} />
        {open > 0 && <div className="text-sm font-medium text-amber-700">{open} task(s) need your acknowledgement</div>}

        {tasks.loading && !tasks.data ? <Spinner /> : list.length === 0 ? (
          <Empty>No tasks for {label} at {station}. New tasks appear here instantly when the controller approves a plan.</Empty>
        ) : (
          <ul className="space-y-3">{list.map((t) => <TaskCard key={t.id} t={t} />)}</ul>
        )}
      </div>
    </Shell>
  );
}

function TaskCard({ t }: { t: Task }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true); setError(null);
    try { await fn(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  };
  return (
    <li>
      <Card className={cx(t.status === "escalated" && "border-rose-300", t.status === "done" && "opacity-60")}>
        <div className="flex flex-wrap items-center gap-2">
          {t.severity && <SeverityBadge s={t.severity} />}
          <Badge tone={taskTone(t.status)}>{t.status === "sent" ? "new" : t.status}</Badge>
          <span className="text-sm text-slate-500">{t.incident_title}</span>
          <span className="ml-auto text-xs text-slate-400">{t.sent_at ? `sent ${hhmm(t.sent_at)}` : `created ${hhmm(t.created_at)}`}</span>
        </div>
        <div className="mt-2 font-medium">{t.title}</div>
        <p className="text-sm text-slate-700">{t.detail}</p>
        {t.status === "escalated" && <p className="mt-1 text-sm text-rose-700">Not acknowledged in time: escalated to the duty controller.</p>}
        {t.waiting_for && t.waiting_for.length > 0 && t.status === "blocked" && (
          <div className="mt-2 rounded-lg bg-slate-50 p-2 text-xs text-slate-600">
            Waiting for:
            <ul className="mt-1 space-y-0.5">
              {t.waiting_for.map((w) => (
                <li key={w.id} className="flex items-center gap-2"><Badge tone={taskTone(w.status as Task["status"])}>{w.status}</Badge>{w.title}</li>
              ))}
            </ul>
          </div>
        )}
        <ErrorBox error={error} />
        <div className="mt-3 flex gap-2">
          {(t.status === "sent" || t.status === "escalated") && (
            <Button size="sm" disabled={busy} onClick={() => act(() => api.ackTask(t.id))}>Acknowledge</Button>
          )}
          {(t.status === "sent" || t.status === "escalated" || t.status === "acknowledged") && (
            <Button size="sm" variant="success" disabled={busy} onClick={() => act(() => api.doneTask(t.id))}>Mark done</Button>
          )}
        </div>
      </Card>
    </li>
  );
}
