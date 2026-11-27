// Client-side notification centre: in-app banners, a bell inbox, unread count in the tab title,
// an optional chime and optional desktop (OS) notifications when the tab is in the background.
// It only reacts to the shared live stream (see live.tsx); it never fetches or polls on its own.
import { useCallback, useEffect, useRef, useState } from "react";
import { Icon, cx, type IconName } from "./ui";

export type NoteTone = "info" | "success" | "warning" | "critical";

export interface Note {
  id: string;
  title: string;
  body?: string;
  tone: NoteTone;
  at: number;
  read: boolean;
  /** Optional call to action shown on the banner and in the inbox. */
  action?: { label: string; run: () => void };
}

export interface NotifyLabels {
  notifications: string; markAllRead: string; empty: string; enableDesktop: string; desktopOn: string;
  sound: string; now: string; dismiss: string;
}

export const NOTIFY_EN: NotifyLabels = {
  notifications: "Notifications", markAllRead: "Mark all read", empty: "You're all caught up.",
  enableDesktop: "Enable desktop alerts", desktopOn: "Desktop alerts on", sound: "Sound", now: "now", dismiss: "Dismiss",
};

const TONE: Record<NoteTone, { icon: IconName; chip: string }> = {
  info: { icon: "bell", chip: "bg-brand-600" },
  success: { icon: "check", chip: "bg-[#34c759]" },
  warning: { icon: "alert", chip: "bg-[#ff9500]" },
  critical: { icon: "alert", chip: "bg-[#ff3b30]" },
};

// ---------------------------------------------------------------- sound (Web Audio, no asset files)
let audio: AudioContext | null = null;
if (typeof window !== "undefined") {
  // Browsers only allow audio after a user gesture: create the context on the first interaction.
  const unlock = () => {
    try { audio ??= new AudioContext(); } catch { /* no audio support */ }
    window.removeEventListener("pointerdown", unlock);
    window.removeEventListener("keydown", unlock);
  };
  window.addEventListener("pointerdown", unlock);
  window.addEventListener("keydown", unlock);
}

function chime(tone: NoteTone) {
  if (!audio || audio.state !== "running") return;
  const notes = tone === "critical" ? [880, 660, 880] : [784, 1047];
  notes.forEach((f, i) => {
    const o = audio!.createOscillator(), g = audio!.createGain();
    const t = audio!.currentTime + i * 0.14;
    o.type = "sine"; o.frequency.value = f;
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(0.12, t + 0.02);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.35);
    o.connect(g).connect(audio!.destination);
    o.start(t); o.stop(t + 0.4);
  });
}

// ---------------------------------------------------------------- controller hook
export function useNotifications(scope: string) {
  const [items, setItems] = useState<Note[]>([]);
  const [banners, setBanners] = useState<string[]>([]);
  const [sound, setSoundState] = useState(() => localStorage.getItem("notify.sound") !== "off");
  const [desktop, setDesktop] = useState(() => typeof Notification !== "undefined" && Notification.permission === "granted");
  const soundRef = useRef(sound);
  soundRef.current = sound;
  const unread = items.filter((n) => !n.read).length;

  // Unread count in the tab title, so a background tab still shows that something arrived.
  const baseTitle = useRef(document.title);
  useEffect(() => {
    document.title = unread ? `(${unread}) ${baseTitle.current}` : baseTitle.current;
  }, [unread]);
  useEffect(() => () => { document.title = baseTitle.current; }, []);

  const dismiss = useCallback((id: string) => setBanners((b) => b.filter((x) => x !== id)), []);

  const push = useCallback((n: Omit<Note, "id" | "at" | "read"> & { id?: string }) => {
    const id = n.id ?? `${scope}-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
    const note: Note = { ...n, id, at: Date.now(), read: false };
    setItems((x) => (x.some((y) => y.id === id) ? x : [note, ...x].slice(0, 50)));
    setBanners((b) => (b.includes(id) ? b : [...b.slice(-2), id]));
    if (n.tone !== "critical") window.setTimeout(() => dismiss(id), 8000);
    if (soundRef.current) chime(n.tone);
    if (document.hidden && typeof Notification !== "undefined" && Notification.permission === "granted") {
      try {
        const os = new Notification(n.title, { body: n.body, tag: id });
        os.onclick = () => { window.focus(); n.action?.run(); os.close(); };
      } catch { /* some browsers only allow notifications from a service worker */ }
    }
  }, [scope, dismiss]);

  const markAllRead = useCallback(() => {
    setItems((x) => x.map((n) => ({ ...n, read: true })));
    setBanners([]); // the inbox is open: the banners would only cover it
  }, []);
  const setSound = useCallback((on: boolean) => {
    localStorage.setItem("notify.sound", on ? "on" : "off");
    setSoundState(on);
  }, []);
  const enableDesktop = useCallback(async () => {
    if (typeof Notification === "undefined") return;
    setDesktop((await Notification.requestPermission()) === "granted");
  }, []);

  return { items, unread, banners, push, dismiss, markAllRead, sound, setSound, desktop, enableDesktop };
}
export type NotifyCtl = ReturnType<typeof useNotifications>;

const ago = (at: number, now: string) => {
  const s = Math.round((Date.now() - at) / 1000);
  return s < 45 ? now : s < 3600 ? `${Math.round(s / 60)}m` : `${Math.round(s / 3600)}h`;
};

// ---------------------------------------------------------------- banners (top-right, like macOS)
export function NotificationBanners({ ctl, labels = NOTIFY_EN }: { ctl: NotifyCtl; labels?: NotifyLabels }) {
  const shown = ctl.banners.map((id) => ctl.items.find((n) => n.id === id)).filter(Boolean) as Note[];
  return (
    <div aria-live="polite" className="pointer-events-none fixed inset-x-3 top-16 z-50 flex flex-col items-end gap-2 sm:inset-x-auto sm:right-4 sm:w-[380px]">
      {shown.map((n) => (
        <div key={n.id} role={n.tone === "critical" ? "alert" : "status"}
          className="pointer-events-auto w-full bg-white/95 backdrop-blur-xl backdrop-saturate-150 animate-[banner-in_320ms_cubic-bezier(0.16,1,0.3,1)_both] rounded-2xl p-3 shadow-raised">
          <div className="flex items-start gap-3">
            <span aria-hidden="true" className={cx("mt-0.5 grid h-8 w-8 shrink-0 place-items-center rounded-[9px] text-white", TONE[n.tone].chip)}>
              <Icon name={TONE[n.tone].icon} className="h-4 w-4" />
            </span>
            <div className="min-w-0 flex-1">
              <div className="flex items-baseline justify-between gap-2">
                <div className="truncate text-[13px] font-semibold text-slate-900">{n.title}</div>
                <span className="shrink-0 text-[11px] text-slate-500">{ago(n.at, labels.now)}</span>
              </div>
              {n.body && <p className="mt-0.5 line-clamp-2 text-[13px] leading-snug text-slate-700">{n.body}</p>}
              {n.action && (
                <button type="button" onClick={() => { n.action!.run(); ctl.dismiss(n.id); }}
                  className="mt-2 rounded-full bg-black/[0.06] px-3 py-1 text-xs font-semibold text-brand-600 transition-colors hover:bg-black/[0.1]">
                  {n.action.label}
                </button>
              )}
            </div>
            <button type="button" aria-label={labels.dismiss} onClick={() => ctl.dismiss(n.id)}
              className="grid h-6 w-6 shrink-0 place-items-center rounded-full text-slate-400 transition-colors hover:bg-black/[0.06] hover:text-slate-700">
              <Icon name="x" className="h-3 w-3" />
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}

// ---------------------------------------------------------------- bell + inbox popover (for the header)
export function NotificationBell({ ctl, labels = NOTIFY_EN }: { ctl: NotifyCtl; labels?: NotifyLabels }) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: Event) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("pointerdown", close);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("pointerdown", close); document.removeEventListener("keydown", esc); };
  }, [open]);

  return (
    <div ref={box} className="relative">
      <button type="button" aria-label={`${labels.notifications}${ctl.unread ? ` (${ctl.unread})` : ""}`} aria-expanded={open}
        onClick={() => { setOpen(!open); if (!open) ctl.markAllRead(); }}
        className={cx("relative grid h-8 w-8 place-items-center rounded-full transition-colors",
          open ? "bg-black/[0.08] text-slate-900" : "text-slate-600 hover:bg-black/[0.05] hover:text-slate-900")}>
        <Icon name="bell" className={cx("h-[18px] w-[18px]", ctl.unread > 0 && "animate-[bell-ring_1s_ease-in-out_2]")} />
        {ctl.unread > 0 && (
          <span className="absolute -right-0.5 -top-0.5 grid h-[18px] min-w-[18px] place-items-center rounded-full bg-[#ff3b30] px-1 text-[10px] font-bold text-white ring-2 ring-white">
            {ctl.unread > 9 ? "9+" : ctl.unread}
          </span>
        )}
      </button>
      {open && (
        <div className="fixed inset-x-3 top-16 z-[60] bg-white/95 backdrop-blur-xl backdrop-saturate-150 animate-pop-in overflow-hidden rounded-2xl shadow-overlay sm:absolute sm:inset-x-auto sm:right-0 sm:top-10 sm:w-[360px]">
          <div className="flex items-center justify-between px-4 pb-2 pt-3">
            <span className="text-[15px] font-semibold text-slate-900">{labels.notifications}</span>
            <label className="flex cursor-pointer items-center gap-2 text-xs text-slate-600">
              {labels.sound}
              <Switch on={ctl.sound} onChange={ctl.setSound} label={labels.sound} />
            </label>
          </div>
          <ul className="max-h-[60vh] overflow-y-auto px-2 pb-2">
            {ctl.items.length === 0 && <li className="px-2 py-8 text-center text-sm text-slate-500">{labels.empty}</li>}
            {ctl.items.map((n) => (
              <li key={n.id}>
                <button type="button" disabled={!n.action} onClick={() => { n.action?.run(); setOpen(false); }}
                  className="flex w-full items-start gap-3 rounded-xl px-2 py-2 text-left transition-colors enabled:hover:bg-black/[0.04]">
                  <span aria-hidden="true" className={cx("mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-[8px] text-white", TONE[n.tone].chip)}>
                    <Icon name={TONE[n.tone].icon} className="h-3.5 w-3.5" />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="flex items-baseline justify-between gap-2">
                      <span className="truncate text-[13px] font-semibold text-slate-900">{n.title}</span>
                      <span className="shrink-0 text-[11px] text-slate-500">{ago(n.at, labels.now)}</span>
                    </span>
                    {n.body && <span className="mt-0.5 line-clamp-2 block text-xs leading-snug text-slate-600">{n.body}</span>}
                  </span>
                </button>
              </li>
            ))}
          </ul>
          {typeof Notification !== "undefined" && (
            <div className="border-t border-black/[0.06] px-4 py-2.5">
              {ctl.desktop
                ? <span className="flex items-center gap-1.5 text-xs text-slate-500"><Icon name="check" className="h-3.5 w-3.5 text-[#34c759]" />{labels.desktopOn}</span>
                : <button type="button" onClick={ctl.enableDesktop} className="text-xs font-semibold text-brand-600 hover:text-brand-700">{labels.enableDesktop}</button>}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function Switch({ on, onChange, label }: { on: boolean; onChange: (v: boolean) => void; label: string }) {
  return (
    <button type="button" role="switch" aria-checked={on} aria-label={label} onClick={() => onChange(!on)}
      className={cx("relative h-[18px] w-8 rounded-full transition-colors", on ? "bg-[#34c759]" : "bg-slate-300")}>
      <span className={cx("absolute top-[2px] h-[14px] w-[14px] rounded-full bg-white shadow transition-transform", on ? "translate-x-[16px]" : "translate-x-[2px]")} />
    </button>
  );
}

/** Small helper for pages: a highlighted-ids set that clears itself after a few seconds. */
export function useFresh(ms = 6000) {
  const [fresh, setFresh] = useState<Set<string>>(new Set());
  const mark = useCallback((id: string) => {
    setFresh((s) => new Set(s).add(id));
    window.setTimeout(() => setFresh((s) => { const n = new Set(s); n.delete(id); return n; }), ms);
  }, [ms]);
  return { fresh, mark };
}

export function scrollToId(id: string) {
  document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "center" });
}

