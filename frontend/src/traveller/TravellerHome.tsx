import { useState } from "react";
import { useParams } from "react-router-dom";
import { api } from "../api";
import { useLiveEvent, useResource } from "../live";
import { Shell } from "../components/Shell";
import { Badge, Button, ErrorBox, Spinner, cx, hhmm, mins } from "../components/ui";
import type { Offer, Service } from "../types";

// Minimal UI copy per language (messages themselves are already localised by the backend).
const T = {
  en: { trip: "My trip", messages: "Messages", options: "Your options", choose: "Choose this", chosen: "Your current plan",
        seats: "seats left", none: "No messages. Your trip is running as planned.", arrive: "arrives", booked: "Booked for you",
        noOptions: "No alternatives available right now.", confirmed: "Done! Your trip has been updated." },
  es: { trip: "Mi viaje", messages: "Mensajes", options: "Sus opciones", choose: "Elegir", chosen: "Su plan actual",
        seats: "plazas", none: "Sin mensajes. Su viaje sigue según lo previsto.", arrive: "llega", booked: "Reservado para usted",
        noOptions: "No hay alternativas disponibles ahora.", confirmed: "¡Hecho! Su viaje se ha actualizado." },
  fr: { trip: "Mon voyage", messages: "Messages", options: "Vos options", choose: "Choisir", chosen: "Votre plan actuel",
        seats: "places", none: "Aucun message. Votre voyage se déroule comme prévu.", arrive: "arrivée", booked: "Réservé pour vous",
        noOptions: "Aucune alternative disponible pour le moment.", confirmed: "C'est fait ! Votre voyage a été mis à jour." },
  de: { trip: "Meine Reise", messages: "Nachrichten", options: "Ihre Optionen", choose: "Auswählen", chosen: "Ihr aktueller Plan",
        seats: "Plätze frei", none: "Keine Nachrichten. Ihre Reise verläuft planmäßig.", arrive: "Ankunft", booked: "Für Sie gebucht",
        noOptions: "Derzeit keine Alternativen verfügbar.", confirmed: "Erledigt! Ihre Reise wurde aktualisiert." },
  hi: { trip: "मेरी यात्रा", messages: "संदेश", options: "आपके विकल्प", choose: "यह चुनें", chosen: "आपकी वर्तमान योजना",
        seats: "सीटें शेष", none: "कोई संदेश नहीं। आपकी यात्रा योजना के अनुसार है।", arrive: "आगमन", booked: "आपके लिए बुक किया गया",
        noOptions: "अभी कोई विकल्प उपलब्ध नहीं है।", confirmed: "हो गया! आपकी यात्रा अपडेट कर दी गई है।" },
};

export default function TravellerHome() {
  const { pid = "" } = useParams();
  const trav = useResource(() => api.traveller(pid), [pid], ["notifications.", "offer.", "plan.executed", "incident.state"]);
  const notes = useResource(() => api.travellerNotifications(pid), [pid], ["notifications."]);
  const offers = useResource(() => api.travellerOffers(pid), [pid], ["notifications.", "offer."]);
  const [newMsg, setNewMsg] = useState(false);

  useLiveEvent(["notifications.sent"], () => { setNewMsg(true); window.setTimeout(() => setNewMsg(false), 5000); });

  if (trav.loading && !trav.data) return <Spinner />;
  if (!trav.data) return <ErrorBox error={trav.error} />;
  const p = trav.data.passenger;
  const t = T[(p.language as keyof typeof T)] ?? T.en;
  const flags = [p.prm && "PRM", p.unaccompanied_minor && "UM", p.medical && "MEDICAL", p.tier === "premium" && "PREMIUM"].filter(Boolean) as string[];

  return (
    <Shell panel="Traveller" accent="bg-sky-600" who={`${p.name} · ${p.language.toUpperCase()}`}>
      <div className="mx-auto max-w-md space-y-4">
        <div className="rounded-2xl bg-gradient-to-br from-sky-600 to-indigo-600 p-5 text-white shadow">
          <div className="text-sm opacity-80">{p.id} · {p.channel} · {p.contact}</div>
          <div className="text-2xl font-semibold">{p.name}</div>
          <div className="mt-1 flex gap-1">{flags.map((f) => <span key={f} className="rounded bg-white/20 px-2 py-0.5 text-xs">{f}</span>)}</div>
        </div>

        <section>
          <h2 className="mb-2 font-semibold">{t.trip}</h2>
          <div className="space-y-2">
            {trav.data.bookings.map((b) => (
              <div key={b.id} className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
                <div className="mb-2 flex items-center justify-between">
                  <span className="text-lg font-semibold">{b.origin} → {b.destination}</span>
                  <Badge tone={b.status === "confirmed" ? "green" : b.status === "disrupted" ? "red" : "blue"}>{b.status.replace("_", " ")}</Badge>
                </div>
                <ol className="space-y-2">{b.legs_detail.map((s) => <Leg key={s.id} s={s} />)}</ol>
              </div>
            ))}
          </div>
        </section>

        <OffersSection offers={offers.data ?? []} t={t} />

        <section>
          <h2 className="mb-2 flex items-center gap-2 font-semibold">
            {t.messages} {newMsg && <span className="h-2 w-2 animate-ping rounded-full bg-sky-500" />}
          </h2>
          {(notes.data ?? []).length === 0
            ? <p className="rounded-xl bg-white p-4 text-sm text-slate-500 shadow-sm">{t.none}</p>
            : (
              <ul className="space-y-2">
                {notes.data!.map((n) => (
                  <li key={n.id} className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
                    <div className="mb-1 flex items-center justify-between text-xs text-slate-500">
                      <span>{n.channel.toUpperCase()}</span><span>{hhmm(n.created_at)} UTC</span>
                    </div>
                    <div className="font-medium">{n.subject}</div>
                    <p className="text-sm text-slate-700">{n.body.replace(/\/travellers\/\S+/, n.offer_ids.length ? "↓" : "")}</p>
                  </li>
                ))}
              </ul>
            )}
        </section>
      </div>
    </Shell>
  );
}

function Leg({ s }: { s: Service }) {
  const delay = Math.round((new Date(s.est_arr).getTime() - new Date(s.sched_arr).getTime()) / 60000);
  const icon = s.mode === "flight" ? "✈" : s.mode === "train" ? "🚆" : "🚌";
  return (
    <li className={cx("flex items-center gap-3 rounded-lg p-2", s.status === "cancelled" ? "bg-rose-50" : "bg-slate-50")}>
      <span className="text-xl">{icon}</span>
      <div className="flex-1 text-sm">
        <div className="font-medium">{s.id} · {s.origin} → {s.destination}</div>
        <div className={cx(s.status === "cancelled" && "line-through", "text-slate-600")}>
          {hhmm(s.est_dep)} – {hhmm(s.est_arr)} UTC
          {delay > 0 && s.status !== "cancelled" && <span className="ml-1 text-amber-700">(+{mins(delay)})</span>}
        </div>
      </div>
      {s.status !== "scheduled" && (
        <Badge tone={s.status === "cancelled" ? "red" : s.status === "delayed" ? "amber" : "slate"}>{s.status}</Badge>
      )}
    </li>
  );
}

function OffersSection({ offers, t }: { offers: Offer[]; t: (typeof T)["en"] }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [ok, setOk] = useState(false);
  const visible = offers.filter((o) => o.status === "open" || o.status === "accepted");
  if (offers.length === 0) return null;

  async function choose(id: string) {
    setBusy(id); setError(null); setOk(false);
    try { await api.acceptOffer(id); setOk(true); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(null); }
  }

  return (
    <section>
      <h2 className="mb-2 font-semibold">{t.options}</h2>
      {ok && <div className="mb-2 rounded-lg bg-emerald-50 px-3 py-2 text-sm text-emerald-800">{t.confirmed}</div>}
      <ErrorBox error={error} />
      {visible.length === 0 ? <p className="text-sm text-slate-500">{t.noOptions}</p> : (
        <ul className="space-y-2">
          {visible.sort((a, b) => Number(b.status === "accepted") - Number(a.status === "accepted") || a.est_arrival.localeCompare(b.est_arrival))
            .map((o) => (
              <li key={o.id} className={cx("rounded-xl border bg-white p-4 shadow-sm",
                o.status === "accepted" ? "border-emerald-400 ring-2 ring-emerald-100" : "border-slate-200")}>
                <div className="flex items-start justify-between gap-2">
                  <div className="text-sm">
                    <div className="font-medium">{o.mode_summary}</div>
                    <div className="text-slate-600">{t.arrive} {hhmm(o.est_arrival)} UTC</div>
                  </div>
                  {o.status === "accepted"
                    ? <Badge tone="green">{o.is_assigned ? t.booked : t.chosen}</Badge>
                    : <Button size="sm" disabled={busy !== null || o.seats_available < 1} onClick={() => choose(o.id)}>
                        {busy === o.id ? "…" : t.choose}
                      </Button>}
                </div>
                {o.status === "open" && <div className="mt-1 text-xs text-slate-500">{o.seats_available} {t.seats}</div>}
              </li>
            ))}
        </ul>
      )}
    </section>
  );
}
