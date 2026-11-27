import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { useResource } from "../live";
import { Shell } from "../components/Shell";
import { Badge, Card, Empty, Icon, Spinner } from "../components/ui";

export default function TravellerPicker() {
  const [q, setQ] = useState("");
  const list = useResource(() => api.travellers(q || undefined), [q], ["notifications."]);
  return (
    <Shell panel="Traveller" accent="bg-sky-600">
      <div className="mx-auto max-w-3xl space-y-5">
        <div>
          <h1 className="text-[28px] font-bold leading-tight tracking-tight text-slate-900 sm:text-[34px]">Choose a traveller</h1>
          <p className="text-sm text-slate-500">See the trip, messages and self-service options as the traveller does.</p>
        </div>
        <Card title="Sign in as a traveller (demo)">
          <div className="relative">
            <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round"
              className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400">
              <circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" />
            </svg>
            <input type="search" aria-label="Search travellers" value={q} onChange={(e) => setQ(e.target.value)}
              placeholder="Search by name or traveller id (e.g. P00214)" className="field w-full pl-9" />
          </div>
          <p className="mt-2 text-xs text-slate-500">
            Without a search, travellers who received disruption messages are listed (priority travellers and
            non-English speakers first).
          </p>
        </Card>
        {list.loading && !list.data ? <Spinner /> : !list.data?.length ? (
          <Empty>No travellers with messages yet. Run a scenario and approve a plan in the control room, or search by name.</Empty>
        ) : (
          <ul className="divide-y divide-slate-100 overflow-hidden rounded-xl border border-slate-200/80 bg-white shadow-card">
            {list.data.map((t) => (
              <li key={t.id}>
                <Link to={`/traveller/${t.id}`} className="group flex items-center gap-3 px-4 py-3 transition-colors hover:bg-slate-50">
                  <span aria-hidden="true" className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-sky-100 text-sm font-semibold text-sky-700">
                    {t.name.split(" ").map((w) => w[0]).slice(0, 2).join("")}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="truncate font-medium text-slate-900 group-hover:text-sky-700">{t.name}</div>
                    <div className="text-xs text-slate-500"><span className="font-mono">{t.id}</span> · {t.language.toUpperCase()} · {t.channel}</div>
                  </div>
                  <div className="flex flex-wrap justify-end gap-1">
                    {t.priority.map((p) => <Badge key={p} tone="orange">{p}</Badge>)}
                    {t.messages > 0 && <Badge tone="blue">{t.messages} message{t.messages > 1 ? "s" : ""}</Badge>}
                  </div>
                  <Icon name="arrowRight" className="text-slate-300 transition-transform group-hover:translate-x-0.5 group-hover:text-slate-500" />
                </Link>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Shell>
  );
}
