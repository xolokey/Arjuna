import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { useResource } from "../live";
import { Shell } from "../components/Shell";
import { Badge, Card, Empty, Spinner } from "../components/ui";

export default function TravellerPicker() {
  const [q, setQ] = useState("");
  const list = useResource(() => api.travellers(q || undefined), [q], ["notifications."]);
  return (
    <Shell panel="Traveller" accent="bg-sky-600">
      <div className="mx-auto max-w-2xl space-y-4">
        <Card title="Sign in as a traveller (demo)">
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search by name or traveller id (e.g. P00214)"
            className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" />
          <p className="mt-2 text-xs text-slate-500">
            Without a search, travellers who received disruption messages are listed (priority travellers and
            non-English speakers first).
          </p>
        </Card>
        {list.loading && !list.data ? <Spinner /> : !list.data?.length ? (
          <Empty>No travellers with messages yet. Run a scenario and approve a plan in the control room, or search by name.</Empty>
        ) : (
          <ul className="divide-y divide-slate-100 rounded-xl border border-slate-200 bg-white">
            {list.data.map((t) => (
              <li key={t.id}>
                <Link to={`/traveller/${t.id}`} className="flex items-center gap-3 px-4 py-2.5 hover:bg-slate-50">
                  <div className="flex-1">
                    <div className="font-medium">{t.name}</div>
                    <div className="text-xs text-slate-500">{t.id} · {t.language.toUpperCase()} · {t.channel}</div>
                  </div>
                  {t.priority.map((p) => <Badge key={p} tone="orange">{p}</Badge>)}
                  {t.messages > 0 && <Badge tone="blue">{t.messages} message{t.messages > 1 ? "s" : ""}</Badge>}
                </Link>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Shell>
  );
}
