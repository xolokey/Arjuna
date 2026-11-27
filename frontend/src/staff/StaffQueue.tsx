import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../api";
import { useLiveEvent, useResource } from "../live";
import { Shell } from "../components/Shell";
import { Badge, Button, Card, Empty, ErrorBox, Icon, SeverityBadge, Spinner, Stat, cx, hhmm, human, type IconName } from "../components/ui";
import { NotificationBanners, NotificationBell, scrollToId, useFresh, useNotifications } from "../components/notify";
import { useAuth } from "../auth";
import type { Task } from "../types";
import { taskTone } from "../admin/ExecutionTab";

const GROUPS: { id: string; title: string; icon: IconName; match: (t: Task) => boolean; tone: string }[] = [
  { id: "action", title: "Needs action", icon: "alert", match: (t) => t.status === "sent" || t.status === "escalated", tone: "text-[#c93400]" },
  { id: "progress", title: "In progress", icon: "activity", match: (t) => t.status === "acknowledged", tone: "text-brand-600" },
  { id: "waiting", title: "Waiting on other teams", icon: "clock", match: (t) => t.status === "blocked", tone: "text-slate-500" },
  { id: "done", title: "Completed", icon: "check", match: (t) => t.status === "done", tone: "text-[#248a3d]" },
];

export default function StaffQueue() {
  const [params, setParams] = useSearchParams();
  const { user } = useAuth();
  // Staff work their own queue (from their account); technicians the maintenance-control queue at their base;
  // controllers can browse any queue.
  const locked = user?.kind === "staff" || user?.kind === "technician";
  const role = user?.kind === "staff" ? user.role ?? "" : user?.kind === "technician" ? "maintenance_control"
    : params.get("role") ?? "customer_service";
  const station = locked ? user?.station ?? "" : params.get("station") ?? "LON";
  const roles = useResource(() => api.staffRoles(), []);
  const tasks = useResource(() => api.tasks({ role, station }), [role, station], ["task.", "plan.executed"]);
  const [showDone, setShowDone] = useState(false);
  const notify = useNotifications(`staff:${role}@${station}`);
  const { fresh, mark } = useFresh(8000);

  // Auto-notify: a task for this role & station became actionable (new, or released by finished dependencies),
  // or one of ours was escalated because nobody acknowledged it in time.
  const mine = (d: Record<string, unknown>) => d.role === role && ((d.station as string | null) ?? "") === station;
  useLiveEvent(["task.sent", "task.escalated"], (m) => {
    if (!mine(m.data)) return;
    const t = m.data as Task;
    mark(t.id);
    const view = { label: "View task", run: () => scrollToId(`task-${t.id}`) };
    if (m.type === "task.sent") {
      notify.push({ id: `sent-${t.id}`, tone: t.severity === "P1" ? "critical" : "warning",
        title: `New task${t.severity ? ` · ${t.severity}` : ""}: ${t.title}`, body: t.detail, action: view });
    } else {
      notify.push({ id: `esc-${t.id}`, tone: "critical", title: `Overdue: ${t.title}`,
        body: "Not acknowledged in time. The duty controller has been alerted.", action: view });
    }
  });

  const label = roles.data?.roles.find((r) => r.id === role)?.label ?? human(role);
  // Instant feedback: show the new status immediately; the live refresh then confirms it (or the card rolls back).
  const setLocal = (id: string, status: Task["status"] | null, prev?: Task["status"]) =>
    tasks.setData((d) => d && d.map((x) => (x.id === id ? { ...x, status: status ?? prev ?? x.status } : x)));
  const all = tasks.data ?? [];
  const list = all.filter((t) => showDone || t.status !== "done");
  const count = (f: (t: Task) => boolean) => all.filter(f).length;
  const needAction = count(GROUPS[0].match);
  const escalated = count((t) => t.status === "escalated");

  return (
    <Shell panel="Staff" accent="bg-emerald-600" who={`${label} · ${station}`} actions={<NotificationBell ctl={notify} />}
      nav={[{ to: `/staff?role=${role}&station=${station}`, label: "My tasks", end: true },
        ...(user?.kind === "staff" ? [] : [{ to: "/staff/technician", label: user?.kind === "technician" ? "Work orders" : "Technician" }])]}>
      <NotificationBanners ctl={notify} />
      <div className="mx-auto max-w-6xl space-y-5">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h1 className="text-[28px] font-bold leading-tight tracking-tight text-slate-900 sm:text-[34px]">My tasks</h1>
            <p className="text-sm text-slate-500">{label} at {station}. You're notified the moment a task needs you.</p>
          </div>
        </div>

        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <Stat icon="alert" label="Needs action" value={needAction} tone={needAction ? "amber" : undefined} />
          <Stat icon="bell" label="Overdue" value={escalated} tone={escalated ? "red" : undefined} />
          <Stat icon="activity" label="In progress" value={count(GROUPS[1].match)} />
          <Stat icon="check" label="Completed" value={count(GROUPS[3].match)} />
        </div>

        <div className="flex flex-wrap items-end gap-3 rounded-2xl bg-white p-3 shadow-card">
          {locked ? (
            <div className="flex min-h-[38px] flex-1 items-center gap-2 text-sm text-slate-600">
              <Icon name="users" className="text-slate-400" />
              Your queue: <span className="font-semibold text-slate-900">{label}</span> at
              <span className="font-semibold text-slate-900">{station || "Network"}</span>
            </div>
          ) : (<>
          <label className="flex min-w-40 flex-1 flex-col gap-1 text-xs font-medium text-slate-600">
            Role
            <select value={role} onChange={(e) => setParams({ role: e.target.value, station })} className="field">
              {roles.data?.roles.map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}
            </select>
          </label>
          <label className="flex min-w-40 flex-1 flex-col gap-1 text-xs font-medium text-slate-600">
            Station
            <select value={station} onChange={(e) => setParams({ role, station: e.target.value })} className="field">
              {roles.data?.stations.map((s) => <option key={s.code} value={s.code}>{s.code} · {s.name}</option>)}
            </select>
          </label>
          </>)}
          <label className="flex h-[38px] cursor-pointer items-center gap-2 text-sm text-slate-600">
            <input type="checkbox" checked={showDone} onChange={(e) => setShowDone(e.target.checked)} /> Show completed
          </label>
        </div>

        <ErrorBox error={tasks.error} />
        {needAction > 0 && (
          <div className="flex items-center gap-2 rounded-2xl bg-[#ff9500]/10 px-4 py-2.5 text-sm font-medium text-[#b25000]">
            <Icon name="alert" />{needAction} task(s) need your acknowledgement
          </div>
        )}

        {tasks.loading && !tasks.data ? <Spinner /> : list.length === 0 ? (
          <Empty>No tasks for {label} at {station}. New tasks appear here instantly when the controller approves a plan.</Empty>
        ) : (
          <div className="space-y-6">
            {GROUPS.map((g) => {
              const items = list.filter(g.match);
              if (!items.length) return null;
              return (
                <section key={g.id} aria-label={g.title}>
                  <h2 className={cx("mb-2 flex items-center gap-2 px-1 text-[13px] font-semibold uppercase tracking-wide", g.tone)}>
                    <Icon name={g.icon} className="h-3.5 w-3.5" />{g.title}
                    <span className="rounded-full bg-black/[0.05] px-2 py-0.5 text-[11px] tabular-nums text-slate-600">{items.length}</span>
                  </h2>
                  <ul className="grid items-start gap-4 lg:grid-cols-2">
                    {items.map((t) => <TaskCard key={t.id} t={t} fresh={fresh.has(t.id)} onLocal={setLocal} />)}
                  </ul>
                </section>
              );
            })}
          </div>
        )}
      </div>
    </Shell>
  );
}

const STATUS_STRIPE: Record<Task["status"], string> = {
  blocked: "bg-slate-300", sent: "bg-amber-400", acknowledged: "bg-sky-500", done: "bg-emerald-500", escalated: "bg-rose-500",
};

function TaskCard({ t, fresh, onLocal }: {
  t: Task; fresh?: boolean; onLocal: (id: string, status: Task["status"] | null, prev?: Task["status"]) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const act = async (next: Task["status"], fn: () => Promise<unknown>) => {
    const prev = t.status;
    setBusy(true); setError(null);
    onLocal(t.id, next);                       // optimistic
    try { await fn(); }
    catch (e) { onLocal(t.id, null, prev); setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  };
  return (
    <li id={`task-${t.id}`} className="scroll-mt-24">
      <Card className={cx("relative overflow-hidden", fresh ? "animate-fresh ring-2 ring-brand-500" : "animate-fade-in",
        t.status === "escalated" && "border-rose-300 ring-1 ring-rose-200", t.status === "done" && "opacity-60")}>
        <span aria-hidden="true" className={cx("absolute inset-y-0 left-0 w-1", STATUS_STRIPE[t.status])} />
        <div className="flex flex-wrap items-center gap-2">
          {t.severity && <SeverityBadge s={t.severity} />}
          <Badge tone={taskTone(t.status)} dot={t.status !== "done"}>{t.status === "sent" ? "new" : t.status}</Badge>
          {fresh && <Badge tone="blue"><Icon name="sparkle" className="h-3 w-3" />just arrived</Badge>}
          <span className="min-w-0 truncate text-sm text-slate-500">{t.incident_title}</span>
          <span className="ml-auto inline-flex items-center gap-1 text-xs tabular-nums text-slate-400">
            <Icon name="clock" className="h-3 w-3" />{t.sent_at ? `sent ${hhmm(t.sent_at)}` : `created ${hhmm(t.created_at)}`}
          </span>
        </div>
        <h2 className="mt-2.5 font-semibold tracking-tight text-slate-900">{t.title}</h2>
        <p className="mt-1 text-sm leading-relaxed text-slate-700">{t.detail}</p>
        {t.status === "escalated" && (
          <p className="mt-2 flex items-center gap-1.5 text-sm font-medium text-rose-700">
            <Icon name="alert" className="text-rose-500" />Not acknowledged in time: escalated to the duty controller.
          </p>
        )}
        {t.waiting_for && t.waiting_for.length > 0 && t.status === "blocked" && (
          <div className="mt-3 rounded-lg bg-slate-50 p-3 text-xs text-slate-600 ring-1 ring-inset ring-slate-200/70">
            <div className="flex items-center gap-1.5 font-semibold text-slate-700"><Icon name="clock" className="h-3.5 w-3.5" />Waiting for:</div>
            <ul className="mt-2 space-y-1.5">
              {t.waiting_for.map((w) => (
                <li key={w.id} className="flex items-center gap-2"><Badge tone={taskTone(w.status as Task["status"])}>{w.status}</Badge>{w.title}</li>
              ))}
            </ul>
          </div>
        )}
        <ErrorBox error={error} />
        <div className="mt-4 flex flex-wrap gap-2 empty:hidden">
          {(t.status === "sent" || t.status === "escalated") && (
            <Button size="sm" disabled={busy} onClick={() => act("acknowledged", () => api.ackTask(t.id))}>Acknowledge</Button>
          )}
          {(t.status === "sent" || t.status === "escalated" || t.status === "acknowledged") && (
            <Button size="sm" variant="success" disabled={busy} onClick={() => act("done", () => api.doneTask(t.id))}>Mark done</Button>
          )}
        </div>
      </Card>
    </li>
  );
}
