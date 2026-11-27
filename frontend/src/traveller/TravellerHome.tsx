import { useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { api } from "../api";
import { useResource } from "../live";
import { Shell } from "../components/Shell";
import { Badge, Button, ErrorBox, Icon, Spinner, cx, hhmm, mins } from "../components/ui";
import { NotificationBanners, NotificationBell, scrollToId, useFresh, useNotifications } from "../components/notify";
import type { Offer, Service } from "../types";

// Minimal UI copy per language (messages themselves are already localised by the backend).
const T = {
  en: { trip: "My trip", messages: "Messages", options: "Your options", choose: "Choose this", chosen: "Your current plan",
        seats: "seats left", none: "No messages. Your trip is running as planned.", arrive: "arrives", booked: "Booked for you",
        noOptions: "No alternatives available right now.", confirmed: "Done! Your trip has been updated.",
        notifications: "Notifications", markAllRead: "Mark all read", empty: "You're all caught up.",
        enableDesktop: "Enable alerts on this device", desktopOn: "Alerts on", sound: "Sound", now: "now", dismiss: "Dismiss",
        view: "View", seeOptions: "See your options", statusOk: "Your trip is on track",
        statusAction: "Your trip is disrupted. Please choose an option below.", statusWorking: "Your trip is disrupted. We're working on it.",
        statusUpdated: "Your trip has been updated", latest: "Latest" },
  es: { trip: "Mi viaje", messages: "Mensajes", options: "Sus opciones", choose: "Elegir", chosen: "Su plan actual",
        seats: "plazas", none: "Sin mensajes. Su viaje sigue según lo previsto.", arrive: "llega", booked: "Reservado para usted",
        noOptions: "No hay alternativas disponibles ahora.", confirmed: "¡Hecho! Su viaje se ha actualizado.",
        notifications: "Notificaciones", markAllRead: "Marcar como leídas", empty: "No tiene notificaciones nuevas.",
        enableDesktop: "Activar alertas en este dispositivo", desktopOn: "Alertas activadas", sound: "Sonido", now: "ahora", dismiss: "Cerrar",
        view: "Ver", seeOptions: "Ver sus opciones", statusOk: "Su viaje sigue según lo previsto",
        statusAction: "Su viaje está afectado. Elija una opción a continuación.", statusWorking: "Su viaje está afectado. Estamos trabajando en ello.",
        statusUpdated: "Su viaje se ha actualizado", latest: "Último" },
  fr: { trip: "Mon voyage", messages: "Messages", options: "Vos options", choose: "Choisir", chosen: "Votre plan actuel",
        seats: "places", none: "Aucun message. Votre voyage se déroule comme prévu.", arrive: "arrivée", booked: "Réservé pour vous",
        noOptions: "Aucune alternative disponible pour le moment.", confirmed: "C'est fait ! Votre voyage a été mis à jour.",
        notifications: "Notifications", markAllRead: "Tout marquer comme lu", empty: "Aucune nouvelle notification.",
        enableDesktop: "Activer les alertes sur cet appareil", desktopOn: "Alertes activées", sound: "Son", now: "maintenant", dismiss: "Fermer",
        view: "Voir", seeOptions: "Voir vos options", statusOk: "Votre voyage se déroule comme prévu",
        statusAction: "Votre voyage est perturbé. Choisissez une option ci-dessous.", statusWorking: "Votre voyage est perturbé. Nous nous en occupons.",
        statusUpdated: "Votre voyage a été mis à jour", latest: "Dernier" },
  de: { trip: "Meine Reise", messages: "Nachrichten", options: "Ihre Optionen", choose: "Auswählen", chosen: "Ihr aktueller Plan",
        seats: "Plätze frei", none: "Keine Nachrichten. Ihre Reise verläuft planmäßig.", arrive: "Ankunft", booked: "Für Sie gebucht",
        noOptions: "Derzeit keine Alternativen verfügbar.", confirmed: "Erledigt! Ihre Reise wurde aktualisiert.",
        notifications: "Mitteilungen", markAllRead: "Alle als gelesen markieren", empty: "Keine neuen Mitteilungen.",
        enableDesktop: "Benachrichtigungen auf diesem Gerät aktivieren", desktopOn: "Benachrichtigungen an", sound: "Ton", now: "jetzt", dismiss: "Schließen",
        view: "Ansehen", seeOptions: "Ihre Optionen ansehen", statusOk: "Ihre Reise verläuft planmäßig",
        statusAction: "Ihre Reise ist gestört. Bitte wählen Sie unten eine Option.", statusWorking: "Ihre Reise ist gestört. Wir kümmern uns darum.",
        statusUpdated: "Ihre Reise wurde aktualisiert", latest: "Neueste" },
  hi: { trip: "मेरी यात्रा", messages: "संदेश", options: "आपके विकल्प", choose: "यह चुनें", chosen: "आपकी वर्तमान योजना",
        seats: "सीटें शेष", none: "कोई संदेश नहीं। आपकी यात्रा योजना के अनुसार है।", arrive: "आगमन", booked: "आपके लिए बुक किया गया",
        noOptions: "अभी कोई विकल्प उपलब्ध नहीं है।", confirmed: "हो गया! आपकी यात्रा अपडेट कर दी गई है।",
        notifications: "सूचनाएँ", markAllRead: "सभी को पढ़ा हुआ चिह्नित करें", empty: "कोई नई सूचना नहीं।",
        enableDesktop: "इस डिवाइस पर अलर्ट चालू करें", desktopOn: "अलर्ट चालू हैं", sound: "ध्वनि", now: "अभी", dismiss: "बंद करें",
        view: "देखें", seeOptions: "अपने विकल्प देखें", statusOk: "आपकी यात्रा योजना के अनुसार है",
        statusAction: "आपकी यात्रा बाधित है। कृपया नीचे एक विकल्प चुनें।", statusWorking: "आपकी यात्रा बाधित है। हम इस पर काम कर रहे हैं।",
        statusUpdated: "आपकी यात्रा अपडेट कर दी गई है", latest: "नवीनतम" },
};

export default function TravellerHome() {
  const { pid = "" } = useParams();
  const trav = useResource(() => api.traveller(pid), [pid], ["notifications.", "offer.", "plan.executed", "incident.state"]);
  const notes = useResource(() => api.travellerNotifications(pid), [pid], ["notifications."]);
  const offers = useResource(() => api.travellerOffers(pid), [pid], ["notifications.", "offer."]);
  const notify = useNotifications(`traveller:${pid}`);
  const { fresh, mark } = useFresh(10000);
  const lang = (trav.data?.passenger.language ?? "en") as keyof typeof T;
  const tRef = useRef(T[lang] ?? T.en);
  tRef.current = T[lang] ?? T.en;

  // Auto-notify: the broadcast only says "messages were sent", so compare this traveller's own inbox
  // before and after the (already live) refresh. Only messages addressed to this traveller raise an alert.
  const seen = useRef<Set<string> | null>(null);
  useEffect(() => {
    if (!notes.data) return;
    if (seen.current === null) { seen.current = new Set(notes.data.map((n) => n.id)); return; }
    for (const n of [...notes.data].reverse()) {
      if (seen.current.has(n.id)) continue;
      seen.current.add(n.id);
      mark(n.id);
      const tt = tRef.current;
      notify.push({ id: `msg-${n.id}`, tone: n.offer_ids.length ? "warning" : "info", title: n.subject,
        body: n.body.replace(/\/travellers\/\S+/, "").trim(),
        action: n.offer_ids.length
          ? { label: tt.seeOptions, run: () => scrollToId("your-options") }
          : { label: tt.view, run: () => scrollToId(`msg-${n.id}`) } });
    }
  }, [notes.data]); // eslint-disable-line react-hooks/exhaustive-deps

  if (trav.loading && !trav.data) return <Spinner />;
  if (!trav.data) return <ErrorBox error={trav.error} />;
  const p = trav.data.passenger;
  const t = T[(p.language as keyof typeof T)] ?? T.en;
  const openOffers = (offers.data ?? []).filter((o) => o.status === "open" && o.seats_available > 0).length;
  const st = trav.data.bookings.some((b) => b.status === "disrupted")
    ? (openOffers ? "action" : "working")
    : trav.data.bookings.some((b) => b.status === "self_rebooked" || b.status === "reaccommodated") ? "updated" : "ok";
  const STATUS = {
    ok: { text: t.statusOk, icon: "check" as const, cls: "bg-[#34c759]/12 text-[#248a3d]", chip: "bg-[#34c759]" },
    updated: { text: t.statusUpdated, icon: "check" as const, cls: "bg-brand-600/10 text-brand-700", chip: "bg-brand-600" },
    action: { text: t.statusAction, icon: "alert" as const, cls: "bg-[#ff9500]/12 text-[#b25000]", chip: "bg-[#ff9500]" },
    working: { text: t.statusWorking, icon: "clock" as const, cls: "bg-[#ff3b30]/10 text-[#d70015]", chip: "bg-[#ff3b30]" },
  }[st];
  const flags = [p.prm && "PRM", p.unaccompanied_minor && "UM", p.medical && "MEDICAL", p.tier === "premium" && "PREMIUM"].filter(Boolean) as string[];

  return (
    <Shell panel="Traveller" accent="bg-sky-600" who={`${p.name} · ${p.language.toUpperCase()}`}
      actions={<NotificationBell ctl={notify} labels={t} />}>
      <NotificationBanners ctl={notify} labels={t} />
      <div className="mx-auto max-w-md space-y-6">
        <div className="relative overflow-hidden rounded-2xl bg-gradient-to-br from-sky-500 via-sky-600 to-brand-600 p-5 text-white shadow-raised">
          <span aria-hidden="true" className="absolute -right-10 -top-10 h-36 w-36 rounded-full bg-white/10" />
          <span aria-hidden="true" className="absolute -bottom-12 right-10 h-24 w-24 rounded-full bg-white/10" />
          <div className="relative">
            <div className="text-xs font-medium text-white/80">{p.id} · {p.channel} · {p.contact}</div>
            <div className="mt-1 text-2xl font-semibold tracking-tight">{p.name}</div>
            {flags.length > 0 && (
              <div className="mt-2 flex flex-wrap gap-1">
                {flags.map((f) => <span key={f} className="rounded-md bg-white/20 px-2 py-0.5 text-xs font-medium ring-1 ring-inset ring-white/25">{f}</span>)}
              </div>
            )}
          </div>
        </div>

        <div role="status" className={cx("-mt-2 flex items-center gap-3 rounded-2xl px-4 py-3 text-sm font-medium", STATUS.cls)}>
          <span aria-hidden="true" className={cx("grid h-7 w-7 shrink-0 place-items-center rounded-full text-white", STATUS.chip)}>
            <Icon name={STATUS.icon} className="h-3.5 w-3.5" />
          </span>
          <span className="flex-1">{STATUS.text}</span>
          {st === "action" && (
            <button type="button" onClick={() => scrollToId("your-options")}
              className="shrink-0 rounded-full bg-[#ff9500] px-3 py-1 text-xs font-semibold text-white">{t.seeOptions}</button>
          )}
        </div>

        <section>
          <h2 className="mb-2.5 text-sm font-semibold uppercase tracking-wider text-slate-500">{t.trip}</h2>
          <div className="space-y-3">
            {trav.data.bookings.map((b) => (
              <div key={b.id} className={cx("overflow-hidden rounded-2xl border bg-white shadow-card",
                b.status === "disrupted" ? "border-rose-200" : "border-slate-200/80")}>
                <div className="flex items-center justify-between gap-3 border-b border-dashed border-slate-200 px-4 py-3">
                  <span className="text-xl font-semibold tracking-tight text-slate-900">
                    {b.origin} <span className="text-slate-300">→</span> {b.destination}
                  </span>
                  <Badge tone={b.status === "confirmed" ? "green" : b.status === "disrupted" ? "red" : "blue"} dot>{b.status.replace("_", " ")}</Badge>
                </div>
                <ol className="space-y-2 p-3">{b.legs_detail.map((s) => <Leg key={s.id} s={s} />)}</ol>
              </div>
            ))}
          </div>
        </section>

        <OffersSection offers={offers.data ?? []} t={t} onReload={offers.reload}
          onChoose={(id) => offers.setData((d) => d && d.map((o) => (o.id === id ? { ...o, status: "accepted", is_assigned: false }
            : o.status === "accepted" ? { ...o, status: "open" } : o)))} />

        <section>
          <h2 className="mb-2.5 flex items-center gap-2 text-sm font-semibold uppercase tracking-wider text-slate-500">
            {t.messages}
            {(notes.data ?? []).length > 0 && (
              <span className="rounded-full bg-sky-100 px-2 py-0.5 text-xs font-semibold tabular-nums normal-case tracking-normal text-sky-700">{notes.data!.length}</span>
            )}

          </h2>
          {(notes.data ?? []).length === 0
            ? (
              <p className="flex items-center gap-3 rounded-2xl border border-slate-200/80 bg-white p-4 text-sm text-slate-600 shadow-card">
                <span className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-emerald-100 text-emerald-600"><Icon name="check" /></span>
                {t.none}
              </p>
            ) : (
              <ul className="space-y-2.5">
                {notes.data!.map((n, i) => (
                  <li key={n.id} id={`msg-${n.id}`} className={cx("scroll-mt-24 rounded-2xl bg-white p-4 shadow-card", fresh.has(n.id) && "animate-fresh ring-2 ring-brand-500")}>
                    <div className="mb-1.5 flex items-center justify-between text-xs text-slate-500">
                      <span className="inline-flex items-center gap-1.5 font-medium">
                        {i === 0 && <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-brand-600" />}{n.channel.toUpperCase()}
                        {i === 0 && <span className="rounded-full bg-brand-600/10 px-1.5 text-[10px] font-semibold text-brand-700">{t.latest}</span>}
                      </span>
                      <span className="tabular-nums">{hhmm(n.created_at)} UTC</span>
                    </div>
                    <div className="font-semibold text-slate-900">{n.subject}</div>
                    <p className="mt-1 text-sm leading-relaxed text-slate-700">{n.body.replace(/\/travellers\/\S+/, n.offer_ids.length ? "↓" : "")}</p>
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
  const icon = s.mode === "flight" ? "plane" : s.mode === "train" ? "train" : "bus";
  return (
    <li className={cx("flex items-center gap-3 rounded-xl p-2.5", s.status === "cancelled" ? "bg-rose-50" : "bg-slate-50")}>
      <span aria-hidden="true" className={cx("grid h-10 w-10 shrink-0 place-items-center rounded-full text-lg shadow-sm ring-1",
        s.status === "cancelled" ? "bg-white text-rose-500 ring-rose-200" : "bg-white text-sky-600 ring-slate-200")}><Icon name={icon} className="h-5 w-5" /></span>
      <div className="min-w-0 flex-1 text-sm">
        <div className="font-semibold text-slate-900"><span className="sr-only">{s.mode} </span>{s.id} · {s.origin_loc ?? s.origin} → {s.destination_loc ?? s.destination}</div>
        <div className={cx(s.status === "cancelled" && "line-through", "tabular-nums text-slate-600")}>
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

function OffersSection({ offers, t, onChoose, onReload }: {
  offers: Offer[]; t: (typeof T)["en"]; onChoose: (id: string) => void; onReload: () => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [ok, setOk] = useState(false);
  const visible = offers.filter((o) => o.status === "open" || o.status === "accepted");
  if (offers.length === 0) return null;

  async function choose(id: string) {
    setBusy(id); setError(null); setOk(false);
    onChoose(id);                               // optimistic: the choice shows immediately
    try { await api.acceptOffer(id); setOk(true); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); onReload(); }   // e.g. seats just sold out
    finally { setBusy(null); }
  }

  return (
    <section>
      <h2 id="your-options" className="mb-2.5 scroll-mt-24 text-sm font-semibold uppercase tracking-wider text-slate-500">{t.options}</h2>
      {ok && (
        <div role="status" className="mb-3 flex animate-pop-in items-center gap-2 rounded-xl bg-emerald-50 px-3 py-2.5 text-sm font-medium text-emerald-800 ring-1 ring-inset ring-emerald-200">
          <Icon name="check" className="text-emerald-600" />{t.confirmed}
        </div>
      )}
      <div className="mb-2 empty:hidden"><ErrorBox error={error} /></div>
      {visible.length === 0 ? <p className="rounded-2xl border border-slate-200/80 bg-white p-4 text-sm text-slate-500 shadow-card">{t.noOptions}</p> : (
        <ul className="space-y-2.5">
          {visible.sort((a, b) => Number(b.status === "accepted") - Number(a.status === "accepted") || a.est_arrival.localeCompare(b.est_arrival))
            .map((o) => (
              <li key={o.id} className={cx("rounded-2xl border bg-white p-4 shadow-card transition-shadow",
                o.status === "accepted" ? "border-emerald-400 ring-2 ring-emerald-100" : "border-slate-200/80 hover:shadow-raised")}>
                <div className="flex items-center justify-between gap-3">
                  <div className="min-w-0 text-sm">
                    <div className="font-semibold text-slate-900">{o.mode_summary}</div>
                    <div className="mt-0.5 text-slate-600">{t.arrive} <span className="font-semibold tabular-nums text-slate-900">{hhmm(o.est_arrival)}</span> UTC</div>
                  </div>
                  {o.status === "accepted"
                    ? <Badge tone="green"><Icon name="check" className="h-3 w-3" />{o.is_assigned ? t.booked : t.chosen}</Badge>
                    : <Button size="sm" disabled={busy !== null || o.seats_available < 1} onClick={() => choose(o.id)}>
                        {busy === o.id ? "…" : t.choose}
                      </Button>}
                </div>
                {o.status === "open" && (
                  <div className={cx("mt-2 inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium tabular-nums ring-1 ring-inset",
                    o.seats_available < 1 ? "bg-slate-100 text-slate-500 ring-slate-200"
                      : o.seats_available <= 5 ? "bg-amber-50 text-amber-800 ring-amber-200" : "bg-slate-50 text-slate-600 ring-slate-200")}>
                    {o.seats_available} {t.seats}
                  </div>
                )}
              </li>
            ))}
        </ul>
      )}
    </section>
  );
}
