import { useState } from "react";
import { api } from "../api";
import { useResource } from "../live";
import { Badge, Card, Icon, Table, Td, cx, hhmm, mins } from "../components/ui";
import type { PlanVersion } from "../types";

export default function ImpactTab({ incidentId, plan }: { incidentId: string; plan: PlanVersion }) {
  const s = plan.impact.summary;
  return (
    <div className="space-y-4">
      <Card title={`Affected services (${plan.impact.services.length})`}
        actions={<div className="flex gap-1.5"><Badge>{s.flights_affected} flights</Badge><Badge>{s.trains_affected} trains</Badge></div>}>
        <Table head={["Service", "Route", "Scheduled", "New dep", "Delay", "Status", "Cause", "Travellers"]}>
          {plan.impact.services.map((x) => (
            <tr key={x.service_id} className={cx(x.cancelled && "bg-rose-50/50")}>
              <Td className="font-mono text-xs font-medium text-slate-700">{x.service_id}</Td>
              <Td><span className="font-medium text-slate-800">{x.origin} → {x.destination}</span> <span className="ml-1 text-xs capitalize text-slate-400">{x.mode}</span></Td>
              <Td className="text-slate-600">{hhmm(x.sched_dep)}</Td>
              <Td className="font-medium">{x.cancelled ? "—" : hhmm(x.new_dep)}</Td>
              <Td className={cx(!x.cancelled && x.delay_min >= 60 && "font-semibold text-amber-700")}>{x.cancelled ? "—" : mins(x.delay_min)}</Td>
              <Td>{x.cancelled ? <Badge tone="red">cancelled</Badge> : <Badge tone="amber">delayed</Badge>}</Td>
              <Td>{x.cause === "knock_on" ? <Badge tone="violet">knock-on</Badge> : <Badge>direct</Badge>}</Td>
              <Td className="font-medium">{x.pax_count}</Td>
            </tr>
          ))}
        </Table>
      </Card>

      <Card title={`Crew duty (${plan.impact.crew.length} pairings)`}>
        {plan.impact.crew.length === 0 ? <p className="flex items-center gap-2 text-sm text-slate-500"><Icon name="check" className="text-emerald-500" />No crew pairings affected.</p> : (
          <Table head={["Pairing", "Crew", "Planned duty", "New duty", "Legal limit", "Status"]}>
            {plan.impact.crew.map((c) => (
              <tr key={c.pairing_id} className={cx(c.breach && "bg-amber-50/70")}>
                <Td className="font-mono text-xs">{c.pairing_id}</Td>
                <Td>{c.crew_ids.length} {c.mode === "train" ? "rail crew" : "crew"}</Td>
                <Td>{mins(c.duty_min_planned)}</Td>
                <Td className={cx(c.breach && "font-semibold text-amber-700")}>{mins(c.duty_min_new)}</Td>
                <Td>{mins(c.max_duty_min)}</Td>
                <Td>{c.breach ? <Badge tone="amber">breach from {c.breach_service}</Badge> : <Badge tone="green">within limit</Badge>}</Td>
              </tr>
            ))}
          </Table>
        )}
      </Card>

      <Passengers incidentId={incidentId} version={plan.version} breakdown={s.priority_breakdown} />
    </div>
  );
}

const PAGE = 50;

function Passengers({ incidentId, version, breakdown }: { incidentId: string; version: number; breakdown: Record<string, number> }) {
  const [reason, setReason] = useState("");
  const [priority, setPriority] = useState(false);
  const [page, setPage] = useState(0);
  const { data } = useResource(
    () => api.passengers(incidentId, { reason, priority_only: priority, version, limit: PAGE, offset: page * PAGE }),
    [incidentId, reason, priority, version, page]);

  return (
    <Card title={`Travellers${data ? ` (${data.total.toLocaleString()})` : ""}`}
      actions={
        <div className="flex items-center gap-2 text-sm">
          <select aria-label="Filter by reason" value={reason} onChange={(e) => { setReason(e.target.value); setPage(0); }}
            className="field py-1">
            <option value="">All reasons</option>
            <option value="cancelled">Cancelled</option>
            <option value="missed_connection">Missed connection</option>
            <option value="delayed">Delayed</option>
          </select>
          <label className="flex cursor-pointer items-center gap-1.5 whitespace-nowrap text-slate-700">
            <input type="checkbox" checked={priority} onChange={(e) => { setPriority(e.target.checked); setPage(0); }} />
            Priority only
          </label>
        </div>
      }>
      {Object.keys(breakdown).length > 0 && (
        <div className="mb-3 flex flex-wrap items-center gap-1.5">
          <span className="mr-1 text-[11px] font-semibold uppercase tracking-wider text-slate-500">Priority</span>
          {Object.entries(breakdown).map(([k, v]) => <Badge key={k} tone={k === "PREMIUM" ? "blue" : "orange"}>{k}: {v}</Badge>)}
        </div>
      )}
      <Table head={["Traveller", "Booking", "Reason", "Affected service", "To", "Est. delay", "Priority"]} dense>
        {data?.items.map((p) => (
          <tr key={p.booking_id}>
            <Td><span className="font-medium text-slate-800">{p.name}</span> <span className="ml-1 font-mono text-xs text-slate-400">{p.passenger_id}</span></Td>
            <Td className="font-mono text-xs">{p.booking_id}</Td>
            <Td>
              <Badge tone={p.reason === "cancelled" ? "red" : p.reason === "missed_connection" ? "orange" : "amber"}>
                {p.reason.replace("_", " ")}
              </Badge>
            </Td>
            <Td className="font-mono">{p.affected_service}</Td>
            <Td>{p.final_destination}</Td>
            <Td>{p.est_arrival_delay_min === null ? <span className="text-rose-600">needs rebooking</span> : mins(p.est_arrival_delay_min)}</Td>
            <Td><div className="flex flex-wrap gap-1">{p.priority_reasons.map((r) => <Badge key={r} tone="orange">{r}</Badge>)}</div></Td>
          </tr>
        ))}
      </Table>
      {data && data.total > PAGE && (
        <nav aria-label="Traveller pages" className="mt-4 flex items-center justify-end gap-3 text-sm">
          <span className="tabular-nums text-slate-500">
            <span className="font-medium text-slate-800">{page * PAGE + 1}–{Math.min((page + 1) * PAGE, data.total)}</span> of {data.total.toLocaleString()}
          </span>
          <div className="inline-flex overflow-hidden rounded-lg shadow-sm ring-1 ring-slate-300">
            <button type="button" aria-label="Previous page" disabled={page === 0} onClick={() => setPage(page - 1)}
              className="px-3 py-1.5 text-slate-700 transition-colors hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40">‹</button>
            <button type="button" aria-label="Next page" disabled={(page + 1) * PAGE >= data.total} onClick={() => setPage(page + 1)}
              className="border-l border-slate-300 px-3 py-1.5 text-slate-700 transition-colors hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40">›</button>
          </div>
        </nav>
      )}
    </Card>
  );
}
