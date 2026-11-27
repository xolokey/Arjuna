import { useState } from "react";
import { api } from "../api";
import { useResource } from "../live";
import { Badge, Button, Card, Empty, ErrorBox, Modal, Spinner, Stat, cx, hhmm, human } from "../components/ui";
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
      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        <Stat label="Staff tasks" value={ts.length} sub={`${done} acknowledged or done`} />
        <Stat label="Escalated tasks" value={ts.filter((t) => t.status === "escalated").length}
          tone={ts.some((t) => t.status === "escalated") ? "red" : undefined} />
        <Stat label="Travellers notified" value={st?.passengers.toLocaleString() ?? "—"} sub={st ? `${st.llm_written} AI-written` : undefined} />
        <Stat label="With self-service options" value={st?.with_offers.toLocaleString() ?? "—"} />
        <div className="flex items-center justify-center rounded-lg border border-slate-200 bg-white p-2">
          {canResolve
            ? <Button variant="secondary" onClick={() => setResolve(true)}>Mark incident resolved</Button>
            : <Badge tone="slate">{human(inc.state)}</Badge>}
        </div>
      </div>

      <div className="h-2 overflow-hidden rounded-full bg-slate-200">
        <div className="h-2 bg-emerald-500 transition-all" style={{ width: `${ts.length ? (done / ts.length) * 100 : 0}%` }} />
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        {([1, 2, 3] as const).map((stage) => {
          const list = ts.filter((t) => t.order === stage);
          return (
            <Card key={stage} title={`${STAGES[stage]} (${list.length})`}>
              {list.length === 0 ? <p className="text-sm text-slate-400">No tasks</p> : (
                <ul className="space-y-2">
                  {list.map((t) => (
                    <li key={t.id} className={cx("rounded-lg border p-2 text-sm", t.status === "escalated" ? "border-rose-200 bg-rose-50" : "border-slate-100")}>
                      <div className="flex items-center gap-2">
                        <Badge tone={taskTone(t.status)}>{t.status}</Badge>
                        <span className="text-xs text-slate-500">{human(t.role)} @ {t.station ?? "network"}</span>
                        <span className="ml-auto text-xs text-slate-400">v{t.plan_version}</span>
                      </div>
                      <div className="mt-1 text-slate-700">{t.detail}</div>
                      {t.status === "blocked" && <div className="mt-1 text-xs text-slate-500">Waiting for {t.depends_on.length} network task(s)</div>}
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
              <li key={n.id} className="rounded-lg bg-slate-50 p-3 text-sm">
                <div className="mb-1 flex items-center gap-2 text-xs text-slate-500">
                  <Badge>{n.language}</Badge><Badge>{n.channel}</Badge><span>{n.recipient_id}</span>
                  <span className="ml-auto">{hhmm(n.created_at)}</span>
                </div>
                <div className="font-medium">{n.subject}</div>
                <div className="text-slate-600">{n.body}</div>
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
              await api.decide(inc.id, { type: "resolve", controller: localStorage.getItem("controller") ?? "Duty controller",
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
    <ul className="space-y-1.5 text-sm">
      {Object.entries(data).sort((a, b) => b[1] - a[1]).map(([k, v]) => (
        <li key={k}>
          <div className="flex justify-between"><span className="truncate">{k}</span><span className="font-medium">{v.toLocaleString()}</span></div>
          <div className="h-1 rounded-full bg-slate-100"><div className="h-1 rounded-full bg-indigo-400" style={{ width: `${(v / total) * 100}%` }} /></div>
        </li>
      ))}
    </ul>
  );
}
