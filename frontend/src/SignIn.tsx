// Demo sign-in: pick a role. Real authentication can replace this later.
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "./api";
import { useResource } from "./live";
import { Button, LiveDot } from "./components/ui";

export default function SignIn() {
  const nav = useNavigate();
  const [name, setName] = useState(localStorage.getItem("controller") ?? "Duty controller");
  const roles = useResource(() => api.staffRoles(), [], ["task."]);
  const [role, setRole] = useState("customer_service");
  const [station, setStation] = useState("LON");
  const counts = roles.data?.open_task_counts ?? {};

  return (
    <div className="mx-auto max-w-5xl p-6">
      <div className="mb-8 flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold">AI Disruption Recovery &amp; Asset Response Orchestrator</h1>
          <p className="text-slate-500">Choose a role. Open several in separate browser tabs to see updates arrive live.</p>
        </div>
        <LiveDot />
      </div>

      <div className="grid gap-4 md:grid-cols-3">
        <Panel color="bg-indigo-600" title="Operations controller"
          text="Monitor incidents, compare recovery options, approve or override, track execution. Includes the scenario simulator.">
          <label className="mb-1 block text-xs text-slate-500">Your name (recorded in the audit log)</label>
          <input value={name} onChange={(e) => setName(e.target.value)}
            className="mb-3 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" />
          <Button onClick={() => { localStorage.setItem("controller", name || "Duty controller"); nav("/admin"); }}>
            Open control room
          </Button>
        </Panel>

        <Panel color="bg-emerald-600" title="Staff"
          text="Task queue for your role and station: acknowledge, complete, see what you are waiting for.">
          <div className="mb-3 grid grid-cols-2 gap-2">
            <select value={role} onChange={(e) => setRole(e.target.value)}
              className="rounded-lg border border-slate-300 px-2 py-2 text-sm">
              {roles.data?.roles.map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}
            </select>
            <select value={station} onChange={(e) => setStation(e.target.value)}
              className="rounded-lg border border-slate-300 px-2 py-2 text-sm">
              {roles.data?.stations.map((s) => <option key={s.code} value={s.code}>{s.code} · {s.name}</option>)}
            </select>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="success" onClick={() => nav(`/staff?role=${role}&station=${station}`)}>Open my tasks</Button>
            <Button variant="secondary" onClick={() => nav("/staff/technician")}>Technician</Button>
          </div>
          {Object.keys(counts).length > 0 && (
            <div className="mt-3 border-t pt-2">
              <div className="mb-1 text-xs text-slate-500">Queues with open tasks</div>
              <div className="flex flex-wrap gap-1">
                {Object.entries(counts).map(([k, n]) => {
                  const [r, s] = k.split("@");
                  return (
                    <Link key={k} to={`/staff?role=${r}&station=${s}`}
                      className="rounded bg-emerald-50 px-2 py-0.5 text-xs text-emerald-800 hover:bg-emerald-100">
                      {r.replace(/_/g, " ")} @ {s || "network"} ({n})
                    </Link>
                  );
                })}
              </div>
            </div>
          )}
        </Panel>

        <Panel color="bg-sky-600" title="Traveller"
          text="Your trip, messages in your language and alternative options you can choose yourself.">
          <Button variant="secondary" onClick={() => nav("/traveller")}>Choose a traveller</Button>
        </Panel>
      </div>
    </div>
  );
}

function Panel({ color, title, text, children }: { color: string; title: string; text: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className={`mb-3 h-1.5 w-10 rounded-full ${color}`} />
      <h2 className="text-lg font-semibold">{title}</h2>
      <p className="mb-4 text-sm text-slate-500">{text}</p>
      <div className="mt-auto">{children}</div>
    </div>
  );
}
