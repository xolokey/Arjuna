import { useState } from "react";
import { api } from "../api";
import { useAuth } from "../auth";
import { useResource } from "../live";
import { Badge, Button, Card, Empty, ErrorBox, Icon, Modal, Spinner, Stat, cx, hhmm, human } from "../components/ui";
import type { Incident, Task } from "../types";

const STAGES = { 1: "1 · Network decisions", 2: "2 · Mobilise resources", 3: "3 · Customer-facing" } as const;
const LANG: Record<string, string> = { en: "English", es: "Spanish", fr: "French", de: "German", hi: "Hindi" };

export function taskTone(s: Task["status"]) {
  return ({ blocked: "slate", sent: "amber", acknowledged: "blue", done: "green", escalated: "red" } as const)[s];
}

export default function ExecutionTab({ inc }: { inc: Incident }) {
  const tasks = useResource(() => api.incidentTasks(inc.id), [inc.id], ["task.", "plan.executed"]);
  const stats = useResource(() => api.notificationStats(inc.id), [inc.id], ["notifications.", "offer."]);
  const sample = useResource(() => api.incidentNotifications(inc.id, "passenger", 6), [inc.id], ["notifications."]);
  const [resolve, setResolve] = useState(false);
  const { user } = useAuth();
  const [error, setError] = useState<string | null>(null);

  if (!inc.approved_option_id) {
    return <Empty>Nothing executed yet. Approve or override a recovery option to start execution.</Empty>;
  }
  if (!tasks.data) return <Spinner />;
  const ts = tasks.data;
  const done = ts.filter((t) => t.status === "done" || t.status === "acknowledged").length;
  const canResolve = inc.state === "executing" || inc.state === "monitoring";
  const st = stats.data;

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
        <Stat icon="check" label="Staff tasks" value={ts.length} sub={`${done} acknowledged or done`} />
        <Stat icon="bell" label="Escalated tasks" value={ts.filter((t) => t.status === "escalated").length}
          tone={ts.some((t) => t.status === "escalated") ? "red" : undefined} />
        <Stat icon="inbox" label="Travellers notified" value={st?.passengers.toLocaleString() ?? "—"} sub={st ? `${st.llm_written} AI-written` : undefined} />
        <Stat icon="users" label="With self-service options" value={st?.with_offers.toLocaleString() ?? "—"} />
        <div className="col-span-2 flex items-center justify-center rounded-xl border border-dashed border-slate-300 bg-white/60 p-3 md:col-span-1">
          {canResolve
            ? <Button variant="secondary" onClick={() => setResolve(true)}>Mark incident resolved</Button>
            : <Badge tone="slate">{human(inc.state)}</Badge>}
        </div>
      </div>

      <div className="rounded-xl border border-slate-200/80 bg-white px-4 py-3 shadow-card">
        <div className="mb-2 flex items-center justify-between text-sm">
          <span className="font-semibold text-slate-700">Execution progress</span>
          <span className="tabular-nums text-slate-500"><span className="font-semibold text-slate-900">{done}</span> of {ts.length} tasks acknowledged or done</span>
        </div>
        <div role="progressbar" aria-label="Execution progress" aria-valuemin={0} aria-valuemax={ts.length} aria-valuenow={done}
          className="h-2.5 overflow-hidden rounded-full bg-slate-100 ring-1 ring-inset ring-slate-200/60">
          <div className="h-full rounded-full bg-gradient-to-r from-emerald-500 to-emerald-400 transition-[width] duration-700 ease-out"
            style={{ width: `${ts.length ? (done / ts.length) * 100 : 0}%` }} />
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        {([1, 2, 3] as const).map((stage) => {
          const list = ts.filter((t) => t.order === stage);
          return (
            <Card key={stage} title={`${STAGES[stage]} (${list.length})`}>
              {list.length === 0 ? <p className="py-2 text-center text-sm text-slate-400">No tasks</p> : (
                <ul className="space-y-2">
                  {list.map((t) => (
                    <li key={t.id} className={cx("rounded-lg border p-3 text-sm transition-colors",
                      t.status === "escalated" ? "border-rose-200 bg-rose-50"
                        : t.status === "done" ? "border-slate-100 bg-slate-50/60" : "border-slate-200 bg-white")}>
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge tone={taskTone(t.status)} dot={t.status !== "done"}>{t.status}</Badge>
                        <span className="text-xs text-slate-500">{human(t.role)} @ {t.station ?? "network"}</span>
                        <span className="ml-auto font-mono text-[11px] text-slate-400">v{t.plan_version}</span>
                      </div>
                      <div className={cx("mt-1.5 leading-relaxed", t.status === "done" ? "text-slate-500" : "text-slate-800")}>{t.detail}</div>
                      {t.status === "blocked" && (
                        <div className="mt-1.5 flex items-center gap-1 text-xs text-slate-500">
                          <Icon name="clock" className="h-3 w-3" />Waiting for {t.depends_on.length} network task(s)
                        </div>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          );
        })}
      </div>

      {st && (
        <div className="grid gap-4 lg:grid-cols-3">
          <Card title="Messages by type">
            <Breakdown data={st.by_subject} />
          </Card>
          <Card title="By language">
            <Breakdown data={Object.fromEntries(Object.entries(st.by_language).map(([k, v]) => [LANG[k] ?? k, v]))} />
          </Card>
          <Card title="By channel">
            <Breakdown data={st.by_channel} />
          </Card>
        </div>
      )}

      {sample.data && sample.data.items.length > 0 && (
        <Card title="Sample of messages sent">
          <ul className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
            {sample.data.items.map((n) => (
              <li key={n.id} className="flex flex-col rounded-xl border border-slate-200/80 bg-slate-50/60 p-3 text-sm">
                <div className="mb-2 flex items-center gap-1.5 text-xs text-slate-500">
                  <Badge tone="blue">{n.language}</Badge><Badge>{n.channel}</Badge>
                  <span className="font-mono">{n.recipient_id}</span>
                  <span className="ml-auto tabular-nums">{hhmm(n.created_at)}</span>
                </div>
                <div className="font-semibold text-slate-900">{n.subject}</div>
                <div className="mt-1 leading-relaxed text-slate-600">{n.body}</div>
              </li>
            ))}
          </ul>
        </Card>
      )}

      <Modal open={resolve} onClose={() => setResolve(false)} title="Resolve incident">
        <p className="text-sm text-slate-600">Close the incident once operations are back to normal. This is recorded in the audit log.</p>
        <ErrorBox error={error} />
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setResolve(false)}>Cancel</Button>
          <Button variant="success" onClick={async () => {
            try {
              await api.decide(inc.id, { type: "resolve", controller: user?.name ?? "Duty controller",
                reason: "Operations back to normal" });
              setResolve(false);
            } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
          }}>Resolve</Button>
        </div>
      </Modal>
    </div>
  );
}

function Breakdown({ data }: { data: Record<string, number> }) {
  const total = Object.values(data).reduce((a, b) => a + b, 0) || 1;
  return (
    <ul className="space-y-2.5 text-sm">
      {Object.entries(data).sort((a, b) => b[1] - a[1]).map(([k, v]) => (
        <li key={k}>
          <div className="mb-1 flex justify-between gap-3">
            <span className="truncate text-slate-700">{k}</span>
            <span className="shrink-0 tabular-nums text-slate-500">
              <span className="font-semibold text-slate-900">{v.toLocaleString()}</span> · {Math.round((v / total) * 100)}%
            </span>
          </div>
          <div className="h-1.5 rounded-full bg-slate-100">
            <div className="h-1.5 rounded-full bg-brand-500" style={{ width: `${(v / total) * 100}%` }} />
          </div>
        </li>
      ))}
    </ul>
  );
}
