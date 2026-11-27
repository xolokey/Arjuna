import { useState } from "react";
import { api } from "../api";
import { useResource } from "../live";
import { Badge, Card, Table, Td, cx, hhmm, mins } from "../components/ui";
import type { PlanVersion } from "../types";

export default function ImpactTab({ incidentId, plan }: { incidentId: string; plan: PlanVersion }) {
  const s = plan.impact.summary;
  return (
    <div className="space-y-4">
      <Card title={`Affected services (${plan.impact.services.length})`}
        actions={<span className="text-xs text-slate-500">{s.flights_affected} flights · {s.trains_affected} trains</span>}>
        <Table head={["Service", "Route", "Scheduled", "New dep", "Delay", "Status", "Cause", "Travellers"]}>
          {plan.impact.services.map((x) => (
            <tr key={x.service_id} className={cx(x.cancelled && "bg-rose-50/50")}>
              <Td className="font-mono">{x.service_id}</Td>
              <Td>{x.origin} → {x.destination} <span className="text-xs text-slate-400">{x.mode}</span></Td>
              <Td>{hhmm(x.sched_dep)}</Td>
              <Td>{x.cancelled ? "—" : hhmm(x.new_dep)}</Td>
              <Td>{x.cancelled ? "—" : mins(x.delay_min)}</Td>
              <Td>{x.cancelled ? <Badge tone="red">cancelled</Badge> : <Badge tone="amber">delayed</Badge>}</Td>
              <Td>{x.cause === "knock_on" ? <Badge tone="violet">knock-on</Badge> : <Badge>direct</Badge>}</Td>
              <Td>{x.pax_count}</Td>
            </tr>
          ))}
        </Table>
      </Card>

      <Card title={`Crew duty (${plan.impact.crew.length} pairings)`}>
        {plan.impact.crew.length === 0 ? <p className="text-sm text-slate-500">No crew pairings affected.</p> : (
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
          <select value={reason} onChange={(e) => { setReason(e.target.value); setPage(0); }}
            className="rounded-md border border-slate-300 px-2 py-1 text-sm">
            <option value="">All reasons</option>
            <option value="cancelled">Cancelled</option>
            <option value="missed_connection">Missed connection</option>
            <option value="delayed">Delayed</option>
          </select>
          <label className="flex items-center gap-1">
            <input type="checkbox" checked={priority} onChange={(e) => { setPriority(e.target.checked); setPage(0); }} />
            Priority only
          </label>
        </div>
      }>
      <div className="mb-3 flex flex-wrap gap-2">
        {Object.entries(breakdown).map(([k, v]) => <Badge key={k} tone={k === "PREMIUM" ? "blue" : "orange"}>{k}: {v}</Badge>)}
      </div>
      <Table head={["Traveller", "Booking", "Reason", "Affected service", "To", "Est. delay", "Priority"]} dense>
        {data?.items.map((p) => (
          <tr key={p.booking_id}>
            <Td><span className="font-medium">{p.name}</span> <span className="text-xs text-slate-400">{p.passenger_id}</span></Td>
            <Td className="font-mono text-xs">{p.booking_id}</Td>
            <Td>
              <Badge tone={p.reason === "cancelled" ? "red" : p.reason === "missed_connection" ? "orange" : "amber"}>
                {p.reason.replace("_", " ")}
              </Badge>
            </Td>
            <Td className="font-mono">{p.affected_service}</Td>
            <Td>{p.final_destination}</Td>
            <Td>{p.est_arrival_delay_min === null ? "needs rebooking" : mins(p.est_arrival_delay_min)}</Td>
            <Td>{p.priority_reasons.map((r) => <Badge key={r} tone="orange">{r}</Badge>)}</Td>
          </tr>
        ))}
      </Table>
      {data && data.total > PAGE && (
        <div className="mt-3 flex items-center justify-end gap-2 text-sm">
          <button disabled={page === 0} onClick={() => setPage(page - 1)} className="rounded px-2 py-1 ring-1 ring-slate-200 disabled:opacity-40">‹</button>
          <span>{page * PAGE + 1}–{Math.min((page + 1) * PAGE, data.total)} of {data.total}</span>
          <button disabled={(page + 1) * PAGE >= data.total} onClick={() => setPage(page + 1)} className="rounded px-2 py-1 ring-1 ring-slate-200 disabled:opacity-40">›</button>
        </div>
      )}
    </Card>
  );
}
