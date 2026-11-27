import { useState } from "react";
import { Link, Outlet } from "react-router-dom";
import { Shell } from "../components/Shell";
import { useLiveEvent } from "../live";

interface Toast { id: number; text: string; link?: string; tone: "red" | "amber" | "blue" }

export default function AdminLayout() {
  const controller = localStorage.getItem("controller") ?? "Duty controller";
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
    <Shell panel="Control room" accent="bg-indigo-600" who={controller}
      nav={[{ to: "/admin", label: "Incidents", end: true }, { to: "/admin/simulator", label: "Simulator & feeds" }]}>
      <Outlet />
      <div className="fixed bottom-4 right-4 z-40 flex w-96 flex-col gap-2">
        {toasts.map((t) => (
          <div key={t.id} className={`rounded-lg border px-4 py-3 text-sm shadow-lg ${
            t.tone === "red" ? "border-rose-200 bg-rose-50 text-rose-800"
              : t.tone === "amber" ? "border-amber-200 bg-amber-50 text-amber-900" : "border-sky-200 bg-sky-50 text-sky-900"}`}>
            {t.link ? <Link to={t.link} className="underline-offset-2 hover:underline">{t.text}</Link> : t.text}
          </div>
        ))}
      </div>
    </Shell>
  );
}
