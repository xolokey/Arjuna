import type { ReactNode } from "react";
import { useLive } from "../live";
import type { IncidentState, Severity } from "../types";

// ---------------------------------------------------------------- formatting
export const hhmm = (iso?: string | null) =>
  iso ? new Date(iso).toISOString().slice(11, 16) : "—";
export const eur = (n: number) =>
  "€" + Math.round(n).toLocaleString("en-GB");
export const pct = (n: number) => `${Math.round(n * 100)}%`;
export const mins = (m: number | null | undefined) => {
  if (m === null || m === undefined) return "—";
  const v = Math.round(m);
  return v >= 60 ? `${Math.floor(v / 60)}h ${String(v % 60).padStart(2, "0")}m` : `${v}m`;
};
export const human = (s: string) => s.replace(/_/g, " ");
export const cx = (...c: (string | false | null | undefined)[]) => c.filter(Boolean).join(" ");

// ---------------------------------------------------------------- primitives
export function Card({ title, actions, children, className }: {
  title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <section className={cx("rounded-xl border border-slate-200 bg-white shadow-sm", className)}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-3 border-b border-slate-100 px-4 py-2.5">
          <h3 className="text-sm font-semibold text-slate-700">{title}</h3>
          <div className="flex items-center gap-2">{actions}</div>
        </header>
      )}
      <div className="p-4">{children}</div>
    </section>
  );
}

export function Button({ children, onClick, variant = "primary", disabled, size = "md", type = "button", title }: {
  children: ReactNode; onClick?: () => void; disabled?: boolean; title?: string;
  variant?: "primary" | "secondary" | "danger" | "ghost" | "success"; size?: "sm" | "md"; type?: "button" | "submit";
}) {
  const v = {
    primary: "bg-indigo-600 text-white hover:bg-indigo-700",
    success: "bg-emerald-600 text-white hover:bg-emerald-700",
    secondary: "bg-white text-slate-700 border border-slate-300 hover:bg-slate-50",
    danger: "bg-rose-600 text-white hover:bg-rose-700",
    ghost: "text-slate-600 hover:bg-slate-100",
  }[variant];
  return (
    <button type={type} title={title} onClick={onClick} disabled={disabled}
      className={cx("inline-flex items-center gap-1.5 rounded-lg font-medium transition disabled:cursor-not-allowed disabled:opacity-50",
        size === "sm" ? "px-2.5 py-1 text-xs" : "px-3.5 py-2 text-sm", v)}>
      {children}
    </button>
  );
}

export function Badge({ children, tone = "slate" }: { children: ReactNode; tone?: Tone }) {
  return <span className={cx("inline-flex items-center rounded-md px-2 py-0.5 text-xs font-medium ring-1 ring-inset", TONES[tone])}>{children}</span>;
}

type Tone = "slate" | "red" | "amber" | "green" | "blue" | "violet" | "orange";
const TONES: Record<Tone, string> = {
  slate: "bg-slate-50 text-slate-700 ring-slate-200",
  red: "bg-rose-50 text-rose-700 ring-rose-200",
  amber: "bg-amber-50 text-amber-800 ring-amber-200",
  orange: "bg-orange-50 text-orange-700 ring-orange-200",
  green: "bg-emerald-50 text-emerald-700 ring-emerald-200",
  blue: "bg-sky-50 text-sky-700 ring-sky-200",
  violet: "bg-violet-50 text-violet-700 ring-violet-200",
};

export function SeverityBadge({ s }: { s: Severity }) {
  const tone: Record<Severity, Tone> = { P1: "red", P2: "orange", P3: "amber", P4: "slate" };
  return <Badge tone={tone[s]}>{s}</Badge>;
}

const STATE_TONE: Record<IncidentState, Tone> = {
  watch: "violet", verified: "blue", analyzed: "blue", awaiting_approval: "amber", executing: "blue",
  monitoring: "green", resolved: "slate", rejected: "slate", dismissed: "slate",
};
export function StateBadge({ s }: { s: IncidentState }) {
  return <Badge tone={STATE_TONE[s]}>{human(s)}</Badge>;
}

export function SourceTag({ s }: { s: "rules" | "llm" }) {
  return s === "llm"
    ? <Badge tone="violet">AI</Badge>
    : <Badge tone="slate">rules</Badge>;
}

export function Stat({ label, value, sub, tone }: { label: string; value: ReactNode; sub?: ReactNode; tone?: "red" | "amber" }) {
  return (
    <div className="rounded-lg border border-slate-200 bg-white px-3 py-2">
      <div className="text-[11px] font-medium uppercase tracking-wide text-slate-500">{label}</div>
      <div className={cx("text-xl font-semibold", tone === "red" && "text-rose-600", tone === "amber" && "text-amber-600")}>{value}</div>
      {sub && <div className="text-xs text-slate-500">{sub}</div>}
    </div>
  );
}

export function Meter({ value, label }: { value: number; label: string }) {
  const color = value >= 0.75 ? "bg-emerald-500" : value >= 0.5 ? "bg-amber-500" : "bg-rose-500";
  return (
    <div className="flex items-center gap-2 text-xs">
      <span className="w-32 shrink-0 text-slate-500">{label}</span>
      <div className="h-1.5 flex-1 rounded-full bg-slate-100">
        <div className={cx("h-1.5 rounded-full", color)} style={{ width: `${Math.max(2, value * 100)}%` }} />
      </div>
      <span className="w-9 text-right font-medium">{pct(value)}</span>
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="rounded-lg border border-dashed border-slate-300 p-6 text-center text-sm text-slate-500">{children}</div>;
}

export function ErrorBox({ error }: { error: string | null }) {
  if (!error) return null;
  return <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">{error}</div>;
}

export function Spinner() {
  return <div className="p-6 text-center text-sm text-slate-400">Loading…</div>;
}

export function LiveDot() {
  const { connected } = useLive();
  return (
    <span className="flex items-center gap-1.5 text-xs text-slate-500" title={connected ? "Receiving live updates" : "Reconnecting…"}>
      <span className={cx("h-2 w-2 rounded-full", connected ? "bg-emerald-500 animate-pulse" : "bg-rose-500")} />
      {connected ? "Live" : "Offline"}
    </span>
  );
}

export function Table({ head, children, dense }: { head: ReactNode[]; children: ReactNode; dense?: boolean }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead className="border-b border-slate-200 text-xs uppercase tracking-wide text-slate-500">
          <tr>{head.map((h, i) => <th key={i} className={cx("font-medium", dense ? "px-2 py-1.5" : "px-3 py-2")}>{h}</th>)}</tr>
        </thead>
        <tbody className="divide-y divide-slate-100">{children}</tbody>
      </table>
    </div>
  );
}

export function Td({ children, className }: { children: ReactNode; className?: string }) {
  return <td className={cx("px-3 py-1.5", className)}>{children}</td>;
}

export function Modal({ open, title, children, onClose }: { open: boolean; title: string; children: ReactNode; onClose: () => void }) {
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4" onClick={onClose}>
      <div className="w-full max-w-lg rounded-xl bg-white shadow-xl" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between border-b px-5 py-3">
          <h3 className="font-semibold">{title}</h3>
          <button onClick={onClose} className="text-slate-400 hover:text-slate-600" aria-label="Close">✕</button>
        </div>
        <div className="p-5">{children}</div>
      </div>
    </div>
  );
}

export function Tabs<T extends string>({ tabs, value, onChange }: { tabs: { id: T; label: ReactNode }[]; value: T; onChange: (t: T) => void }) {
  return (
    <div className="flex gap-1 border-b border-slate-200">
      {tabs.map((t) => (
        <button key={t.id} onClick={() => onChange(t.id)}
          className={cx("-mb-px border-b-2 px-3 py-2 text-sm font-medium",
            value === t.id ? "border-indigo-600 text-indigo-700" : "border-transparent text-slate-500 hover:text-slate-700")}>
          {t.label}
        </button>
      ))}
    </div>
  );
}
