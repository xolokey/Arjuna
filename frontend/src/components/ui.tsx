import { useEffect, useId, useRef, useState, type ReactNode } from "react";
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

// ---------------------------------------------------------------- icons
// Small inline SVG set (no icon dependency). Decorative: always aria-hidden.
const ICONS = {
  alert: "M12 9v4m0 4h.01M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0Z",
  check: "M20 6 9 17l-5-5",
  x: "M18 6 6 18M6 6l12 12",
  inbox: "M22 12h-6l-2 3h-4l-2-3H2m20 0v6a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2v-6m20 0-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11L2 12",
  sparkle: "M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3Zm7 12 .8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8L19 15Z",
  info: "M12 16v-4m0-4h.01M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z",
  arrowRight: "M5 12h14m-6-6 6 6-6 6",
  clock: "M12 6v6l4 2m6-2a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z",
  users: "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2m20 0v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z",
  activity: "M22 12h-4l-3 9L9 3l-3 9H2",
  bell: "M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9m-4.27 13a2 2 0 0 1-3.46 0",
  cpu: "M9 2v2m6-2v2M9 20v2m6-2v2M2 9h2m-2 6h2m16-6h2m-2 6h2M6 4h12a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Zm3 5h6v6H9z",
  flag: "M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1zm0 7v-7",
  plane: "M17.8 19.2 16 11l3.5-3.5C21 6 21.5 4 21 3c-1-.5-3 0-4.5 1.5L13 8 4.8 6.2c-.5-.1-.9.1-1.1.5l-.3.5c-.2.5-.1 1 .3 1.3L9 12l-2 3H4l-1 1 3 2 2 3 1-1v-3l3-2 3.5 5.3c.3.4.8.5 1.3.3l.5-.2c.4-.3.6-.7.5-1.2z",
  train: "M8 3h8a4 4 0 0 1 4 4v8a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3V7a4 4 0 0 1 4-4Zm-4 8h16M12 3v8m-4 7-2 3m10-3 2 3M8 15h.01M16 15h.01",
  bus: "M8 6v6m7-6v6M2 12h19.6M18 18h3s.5-1.7.8-2.8c.1-.4.2-.8.2-1.2 0-.4-.1-.8-.2-1.2l-1.4-5C20.1 6.8 19.1 6 18 6H4a2 2 0 0 0-2 2v10h3m2 0h8m-8 0a2 2 0 1 1-4 0 2 2 0 0 1 4 0Zm10 0a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z",
  shield: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10Z",
  wrench: "M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76Z",
  zap: "M13 2 3 14h9l-1 8 10-12h-9l1-8Z",
} as const;
export type IconName = keyof typeof ICONS;

export function Icon({ name, className }: { name: IconName; className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round"
      strokeLinejoin="round" aria-hidden="true" className={cx("h-4 w-4 shrink-0", className)}>
      <path d={ICONS[name]} />
    </svg>
  );
}

/** Product mark: a route that bends around a disruption and recovers. */
export function Logo({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" aria-hidden="true" className={cx("h-8 w-8 shrink-0", className)}>
      <defs>
        <linearGradient id="dr-logo-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#5ac8fa" /><stop offset="1" stopColor="#007aff" />
        </linearGradient>
      </defs>
      <rect width="32" height="32" rx="7.5" fill="url(#dr-logo-g)" />
      <path d="M7 22c4 0 5-12 9-12s5 8 9 8" fill="none" stroke="white" strokeWidth="2.6" strokeLinecap="round" />
      <circle cx="7" cy="22" r="2.4" fill="white" />
      <circle cx="25" cy="18" r="2.4" fill="white" fillOpacity=".85" />
    </svg>
  );
}

// ---------------------------------------------------------------- primitives
export function Card({ title, actions, children, className, bodyClassName }: {
  title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; bodyClassName?: string;
}) {
  return (
    <section className={cx("rounded-2xl border border-transparent bg-white shadow-card", className)}>
      {(title || actions) && (
        <header className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 border-b border-slate-200/70 px-5 py-3.5">
          <h3 className="text-[15px] font-semibold tracking-tight text-slate-900">{title}</h3>
          {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
        </header>
      )}
      <div className={cx("p-5", bodyClassName)}>{children}</div>
    </section>
  );
}

type ButtonVariant = "primary" | "secondary" | "danger" | "ghost" | "success";
const BUTTON_VARIANTS: Record<ButtonVariant, string> = {
  primary: "bg-brand-600 text-white hover:bg-brand-500 active:bg-brand-700",
  success: "bg-[#34c759] text-white hover:bg-[#30b752] active:bg-[#28a745]",
  secondary: "bg-slate-200/70 text-brand-600 hover:bg-slate-200 active:bg-slate-300/80",
  danger: "bg-[#ff3b30] text-white hover:bg-[#ff5147] active:bg-[#e0352b]",
  ghost: "text-brand-600 hover:bg-brand-50 active:bg-brand-100",
};

export function Button({ children, onClick, variant = "primary", disabled, size = "md", type = "button", title }: {
  children: ReactNode; onClick?: () => void; disabled?: boolean; title?: string;
  variant?: ButtonVariant; size?: "sm" | "md"; type?: "button" | "submit";
}) {
  return (
    <button type={type} title={title} onClick={onClick} disabled={disabled}
      className={cx(
        "inline-flex select-none items-center justify-center gap-1.5 whitespace-nowrap rounded-full font-medium",
        "transition-[background-color,transform] duration-150 active:scale-[0.97] disabled:cursor-not-allowed disabled:opacity-40 disabled:active:scale-100",
        size === "sm" ? "h-7 px-3 text-[13px]" : "h-9 px-4 text-[15px]",
        BUTTON_VARIANTS[variant])}>
      {children}
    </button>
  );
}

type Tone = "slate" | "red" | "amber" | "green" | "blue" | "violet" | "orange";
const TONES: Record<Tone, string> = {
  slate: "bg-slate-100 text-slate-600",
  red: "bg-[#ff3b30]/10 text-[#d70015]",
  amber: "bg-[#ff9f0a]/12 text-[#b25000]",
  orange: "bg-[#ff9500]/12 text-[#c93400]",
  green: "bg-[#34c759]/12 text-[#248a3d]",
  blue: "bg-brand-600/10 text-brand-700",
  violet: "bg-[#af52de]/10 text-[#8944ab]",
};
const DOTS: Record<Tone, string> = {
  slate: "bg-slate-400", red: "bg-[#ff3b30]", amber: "bg-[#ff9f0a]", orange: "bg-[#ff9500]",
  green: "bg-[#34c759]", blue: "bg-brand-600", violet: "bg-[#af52de]",
};

export function Badge({ children, tone = "slate", dot }: { children: ReactNode; tone?: Tone; dot?: boolean }) {
  return (
    <span className={cx("inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-medium", TONES[tone])}>
      {dot && <span aria-hidden="true" className={cx("h-1.5 w-1.5 rounded-full", DOTS[tone])} />}
      {children}
    </span>
  );
}

export function SeverityBadge({ s }: { s: Severity }) {
  const tone: Record<Severity, Tone> = { P1: "red", P2: "orange", P3: "amber", P4: "slate" };
  return <span title={`Severity ${s}`}><Badge tone={tone[s]}><span className="font-semibold">{s}</span></Badge></span>;
}

const STATE_TONE: Record<IncidentState, Tone> = {
  watch: "violet", verified: "blue", analyzed: "blue", awaiting_approval: "amber", executing: "blue",
  monitoring: "green", resolved: "slate", rejected: "slate", dismissed: "slate",
};
const CLOSED_STATES = new Set<IncidentState>(["resolved", "rejected", "dismissed"]);
export function StateBadge({ s }: { s: IncidentState }) {
  return <Badge tone={STATE_TONE[s]} dot={!CLOSED_STATES.has(s)}>{human(s)}</Badge>;
}

export function SourceTag({ s }: { s: "rules" | "llm" }) {
  return s === "llm"
    ? <span title="Written by the AI review"><Badge tone="violet"><Icon name="sparkle" className="h-3 w-3" />AI</Badge></span>
    : <span title="Produced by the deterministic rules engine"><Badge tone="slate">rules</Badge></span>;
}

export function Stat({ label, value, sub, tone, icon }: {
  label: string; value: ReactNode; sub?: ReactNode; tone?: "red" | "amber"; icon?: IconName;
}) {
  return (
    <div className="relative min-w-0 overflow-hidden rounded-2xl bg-white px-4 py-3.5 shadow-card">
      <div className="flex items-center gap-2">
        {icon && (
          <span aria-hidden="true" className={cx("grid h-7 w-7 shrink-0 place-items-center rounded-full text-white",
            tone === "red" ? "bg-[#ff3b30]" : tone === "amber" ? "bg-[#ff9500]" : "bg-brand-600")}>
            <Icon name={icon} className="h-3.5 w-3.5" />
          </span>
        )}
        <div className="truncate text-[13px] font-medium text-slate-500">{label}</div>
      </div>
      <div className={cx("mt-2 truncate text-[28px] font-bold leading-none tracking-tight tabular-nums",
        tone === "red" ? "text-[#ff3b30]" : tone === "amber" ? "text-[#ff9500]" : "text-slate-900")}>
        {typeof value === "number" ? <AnimatedNumber value={value} /> : value}
      </div>
      {sub && <div className="mt-1.5 text-xs text-slate-500">{sub}</div>}
    </div>
  );
}

/** Counts smoothly to a new value (live counters), instead of jumping. */
export function AnimatedNumber({ value, ms = 450 }: { value: number; ms?: number }) {
  const [shown, setShown] = useState(value);
  const from = useRef(value);
  useEffect(() => {
    const start = from.current;
    if (start === value || window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      from.current = value; setShown(value); return;
    }
    const t0 = performance.now();
    let raf = 0;
    const step = (t: number) => {
      const k = Math.min(1, (t - t0) / ms);
      const eased = 1 - Math.pow(1 - k, 3);
      const v = Math.round(start + (value - start) * eased);
      from.current = v;
      setShown(v);
      if (k < 1) raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [value, ms]);
  return <>{shown.toLocaleString()}</>;
}

export function Meter({ value, label }: { value: number; label: string }) {
  const color = value >= 0.75 ? "bg-[#34c759]" : value >= 0.5 ? "bg-[#ff9500]" : "bg-[#ff3b30]";
  return (
    <div className="flex items-center gap-3 text-xs">
      <span className="w-36 shrink-0 text-slate-600">{label}</span>
      <div role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(value * 100)}
        className="h-1.5 flex-1 overflow-hidden rounded-full bg-slate-200/80">
        <div className={cx("h-full rounded-full transition-[width] duration-500 ease-out", color)}
          style={{ width: `${Math.max(2, Math.min(1, value) * 100)}%` }} />
      </div>
      <span className="w-10 text-right font-semibold tabular-nums text-slate-700">{pct(value)}</span>
    </div>
  );
}

export function Empty({ children, icon = "inbox" }: { children: ReactNode; icon?: IconName }) {
  return (
    <div className="flex flex-col items-center gap-2 rounded-2xl bg-white px-6 py-12 text-center text-sm text-slate-500 shadow-card">
      <span className="grid h-10 w-10 place-items-center rounded-full bg-slate-100 text-slate-400">
        <Icon name={icon} className="h-5 w-5" />
      </span>
      <div className="max-w-md">{children}</div>
    </div>
  );
}

export function ErrorBox({ error }: { error: string | null }) {
  if (!error) return null;
  return (
    <div role="alert" className="flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
      <Icon name="alert" className="mt-0.5 text-rose-500" />
      <span>{error}</span>
    </div>
  );
}

/** Placeholder block with a shimmer. Size it with className (e.g. "h-4 w-32"). */
export function Skeleton({ className }: { className?: string }) {
  return (
    <div aria-hidden="true" className={cx(
      "animate-shimmer rounded-md bg-[length:200%_100%] bg-gradient-to-r from-slate-100 via-slate-200/70 to-slate-100", className)} />
  );
}

/** Page/section loading state: a skeleton outline of cards, announced to screen readers. */
export function Spinner() {
  return (
    <div role="status" aria-live="polite" className="space-y-3 p-2">
      <span className="sr-only">Loading…</span>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-[74px] rounded-xl" />)}
      </div>
      <div className="space-y-3 rounded-xl border border-slate-200/80 bg-white p-4 shadow-card">
        <Skeleton className="h-4 w-48" />
        <Skeleton className="h-3 w-full" />
        <Skeleton className="h-3 w-5/6" />
        <Skeleton className="h-3 w-2/3" />
      </div>
    </div>
  );
}

export function LiveDot() {
  const { connected } = useLive();
  return (
    <span role="status" className={cx("inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium",
      connected ? "bg-[#34c759]/12 text-[#248a3d]" : "bg-[#ff3b30]/10 text-[#d70015]")}
      title={connected ? "Receiving live updates" : "Reconnecting…"}>
      <span aria-hidden="true" className="relative flex h-2 w-2">
        {connected && <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-[#34c759] opacity-50" />}
        <span className={cx("relative inline-flex h-2 w-2 rounded-full", connected ? "bg-[#34c759]" : "bg-[#ff3b30]")} />
      </span>
      {connected ? "Live" : "Offline"}
    </span>
  );
}

export function Table({ head, children, dense }: { head: ReactNode[]; children: ReactNode; dense?: boolean }) {
  return (
    <div className="-mx-4 overflow-x-auto px-4">
      <table className="w-full text-left text-sm tabular-nums">
        <thead className="border-b border-slate-200 text-xs text-slate-500">
          <tr>{head.map((h, i) => <th key={i} scope="col" className={cx("whitespace-nowrap font-medium", dense ? "px-2 py-1.5" : "px-3 py-2")}>{h}</th>)}</tr>
        </thead>
        <tbody className="divide-y divide-slate-100 [&>tr]:transition-colors [&>tr:hover]:bg-slate-50/80">{children}</tbody>
      </table>
    </div>
  );
}

export function Td({ children, className }: { children: ReactNode; className?: string }) {
  return <td className={cx("px-3 py-2", className)}>{children}</td>;
}

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

export function Modal({ open, title, children, onClose }: { open: boolean; title: string; children: ReactNode; onClose: () => void }) {
  const titleId = useId();
  const panel = useRef<HTMLDivElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  useEffect(() => {
    if (!open) return;
    const previouslyFocused = document.activeElement as HTMLElement | null;
    const el = panel.current;
    // Focus the first form field (or the panel) unless something inside already took focus (autoFocus).
    if (el && !el.contains(document.activeElement)) {
      const field = el.querySelector<HTMLElement>("input, textarea, select");
      (field ?? el).focus();
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.stopPropagation(); closeRef.current(); return; }
      if (e.key !== "Tab" || !el) return;
      const items = Array.from(el.querySelectorAll<HTMLElement>(FOCUSABLE));
      if (!items.length) return;
      const first = items[0], last = items[items.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    };
    document.addEventListener("keydown", onKey);
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = overflow;
      previouslyFocused?.focus?.();
    };
  }, [open]);

  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex animate-fade-in items-end justify-center bg-black/25 p-4 sm:items-center"
      onClick={onClose}>
      <div ref={panel} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1}
        className="w-full max-w-lg animate-pop-in rounded-3xl bg-white shadow-overlay focus:outline-none"
        onClick={(e) => e.stopPropagation()}>
        <div className="flex items-start justify-between gap-4 px-6 pb-1 pt-5">
          <h3 id={titleId} className="text-lg font-semibold tracking-tight text-slate-900">{title}</h3>
          <button onClick={onClose} aria-label="Close"
            className="grid h-7 w-7 shrink-0 place-items-center rounded-full bg-slate-100 text-slate-500 transition-colors hover:bg-slate-200 hover:text-slate-700">
            <Icon name="x" className="h-3.5 w-3.5" />
          </button>
        </div>
        <div className="px-6 pb-6 pt-3">{children}</div>
      </div>
    </div>
  );
}

// Tabs stay plain <button>s: the e2e test finds them with getByRole("button", { name }).
// Styled as an Apple segmented control.
export function Tabs<T extends string>({ tabs, value, onChange }: { tabs: { id: T; label: ReactNode }[]; value: T; onChange: (t: T) => void }) {
  return (
    <div className="max-w-full overflow-x-auto">
      <div className="inline-flex min-w-max gap-0.5 rounded-[10px] bg-slate-200/70 p-0.5">
        {tabs.map((t) => {
          const active = value === t.id;
          return (
            <button key={t.id} type="button" onClick={() => onChange(t.id)} aria-current={active ? "page" : undefined}
              className={cx("inline-flex items-center gap-1.5 whitespace-nowrap rounded-lg px-3.5 py-1.5 text-[13px] font-medium transition-all duration-150",
                active ? "bg-white text-slate-900 shadow-[0_1px_3px_rgb(0_0_0/0.1),0_0_0_0.5px_rgb(0_0_0/0.04)]" : "text-slate-600 hover:text-slate-900")}>
              {t.label}
            </button>
          );
        })}
      </div>
    </div>
  );
}
