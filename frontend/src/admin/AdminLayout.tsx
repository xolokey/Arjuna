import { Suspense, useState } from "react";
import { Link, Outlet } from "react-router-dom";
import { Shell } from "../components/Shell";
import { useLiveEvent } from "../live";
import { useAuth } from "../auth";
import { Icon, Spinner, cx } from "../components/ui";

const TOAST = {
  red: { border: "border-rose-200", icon: "bg-rose-100 text-rose-600" },
  amber: { border: "border-amber-200", icon: "bg-amber-100 text-amber-700" },
  blue: { border: "border-sky-200", icon: "bg-sky-100 text-sky-600" },
} as const;

interface Toast { id: number; text: string; link?: string; tone: "red" | "amber" | "blue" }

export default function AdminLayout() {
  const controller = useAuth().user?.name ?? "Duty controller";
  const [toasts, setToasts] = useState<Toast[]>([]);

  const push = (t: Omit<Toast, "id">) => {
    const id = Date.now() + Math.random();
    setToasts((x) => [...x.slice(-3), { ...t, id }]);
    window.setTimeout(() => setToasts((x) => x.filter((y) => y.id !== id)), 8000);
  };

  // Controller-level alerts, wherever the controller is in the console.
  useLiveEvent(["incident.escalated", "plan.proposed", "incident.replan", "plan.enriched", "error"], (m) => {
    if (m.type === "plan.enriched") {
      if (m.data.notes?.length) push({ tone: "amber", text: `AI advisory on plan v${m.data.version}: possible false alarm`, link: `/admin/incidents/${m.data.id}` });
      return;
    }
    if (m.type === "incident.escalated")
      push({ tone: "red", text: `Escalated: ${m.data.title} (${m.data.severity}) is waiting for a decision`, link: `/admin/incidents/${m.data.id}` });
    else if (m.type === "plan.proposed")
      push({ tone: "amber", text: `Plan v${m.data.version} ready for approval`, link: `/admin/incidents/${m.data.id}` });
    else if (m.type === "incident.replan")
      push({ tone: "blue", text: "New information received: re-planning", link: `/admin/incidents/${m.data.id}` });
    else push({ tone: "red", text: m.data.message ?? "Processing error" });
  });

  return (
    <Shell panel="Control room" accent="bg-brand-600" who={controller}
      nav={[{ to: "/admin", label: "Incidents", end: true }, { to: "/admin/simulator", label: "Simulator & feeds" }]}>
      <Suspense fallback={<Spinner />}><Outlet /></Suspense>
      <div aria-live="polite" className="pointer-events-none fixed inset-x-4 bottom-4 z-40 flex flex-col items-end gap-2 sm:inset-x-auto sm:right-4 sm:w-96">
        {toasts.map((t) => (
          <div key={t.id} role="status" className={cx(
            "pointer-events-auto flex w-full animate-pop-in items-start gap-3 rounded-xl border bg-white py-3 pl-3 pr-2 text-sm shadow-raised",
            TOAST[t.tone].border)}>
            <span className={cx("mt-0.5 grid h-6 w-6 shrink-0 place-items-center rounded-full", TOAST[t.tone].icon)}>
              <Icon name={t.tone === "blue" ? "info" : "alert"} className="h-3.5 w-3.5" />
            </span>
            <div className="min-w-0 flex-1 pt-0.5 text-slate-800">
              {t.link
                ? <Link to={t.link} className="font-medium underline-offset-2 hover:underline">{t.text}</Link>
                : t.text}
            </div>
            <button type="button" aria-label="Dismiss" onClick={() => setToasts((x) => x.filter((y) => y.id !== t.id))}
              className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-slate-400 transition-colors hover:bg-slate-100 hover:text-slate-700">
              <Icon name="x" className="h-3.5 w-3.5" />
            </button>
          </div>
        ))}
      </div>
    </Shell>
  );
}
