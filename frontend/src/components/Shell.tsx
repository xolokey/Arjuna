import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, NavLink, useLocation, useNavigate } from "react-router-dom";
import { initials, useAuth } from "../auth";
import { Icon, cx, LiveDot, Logo } from "./ui";

const KIND_LABEL = { controller: "Operations controller", staff: "Staff", technician: "Field technician", traveller: "Traveller" };

export function Shell({ panel, accent, nav, who, actions, children }: {
  panel: string; accent: string; nav?: { to: string; label: ReactNode; end?: boolean }[];
  who?: ReactNode; actions?: ReactNode; children: ReactNode;
}) {
  const loc = useLocation();
  return (
    <div className="min-h-screen">
      <a href="#main"
        className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-50 focus:rounded-lg focus:bg-white focus:px-3 focus:py-2 focus:text-sm focus:font-medium focus:shadow-raised">
        Skip to content
      </a>
      <header className="material sticky top-0 z-30 border-b border-black/[0.08]">
        <div className="flex min-h-13 flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2 sm:flex-nowrap sm:gap-6 sm:py-0">
          <Link to="/" viewTransition className="flex min-w-0 shrink-0 items-center gap-2.5 tracking-tight">
            <Logo />
            <span className="hidden flex-col leading-none md:flex">
              <span className="text-[15px] font-semibold text-slate-900">Disruption Recovery</span>
              <span className="mt-0.5 text-[10px] font-medium uppercase tracking-[0.14em] text-slate-400">Orchestrator</span>
            </span>
            <span className="inline-flex items-center gap-1.5 rounded-full bg-black/[0.05] py-1 pl-2 pr-2.5 text-xs font-semibold text-slate-700 md:ml-2">
              <span aria-hidden="true" className={cx("h-2 w-2 rounded-full", accent)} />{panel}
            </span>
          </Link>
          {nav && nav.length > 0 && (
            <nav aria-label={`${panel} navigation`} className="order-last -mx-1 flex w-full min-w-0 gap-1 overflow-x-auto px-1 sm:order-none sm:mx-0 sm:w-auto sm:px-0">
              {nav.map((n) => (
                <NavLink key={n.to} to={n.to} end={n.end} viewTransition
                  className={({ isActive }) => cx("whitespace-nowrap rounded-full px-3.5 py-1.5 text-[13px] font-medium transition-colors",
                    isActive ? "bg-black/[0.06] text-slate-900" : "text-slate-500 hover:bg-black/[0.04] hover:text-slate-900")}>
                  {n.label}
                </NavLink>
              ))}
            </nav>
          )}
          <div className="ml-auto flex shrink-0 items-center gap-2 sm:gap-3">
            {actions}
            <LiveDot />
            <UserMenu context={who} />
          </div>
        </div>
      </header>
      {/* Keyed by route so every screen change eases in (View Transitions handle the cross-fade where supported). */}
      <main key={loc.pathname} id="main" tabIndex={-1} className="page-enter w-full px-4 py-5 focus:outline-none sm:px-6 sm:py-6 2xl:px-10">
        {children}
      </main>
    </div>
  );
}

function UserMenu({ context }: { context?: ReactNode }) {
  const { user, logout } = useAuth();
  const nav = useNavigate();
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
  if (!user) return null;

  const signOut = async () => {
    setOpen(false);
    await logout();
    nav("/login", { replace: true, viewTransition: true });
  };

  return (
    <div ref={box} className="relative">
      <button type="button" aria-label={`Account: ${user.name}`} aria-expanded={open} onClick={() => setOpen(!open)}
        className={cx("flex items-center gap-2 rounded-full py-0.5 pl-0.5 pr-0.5 transition-colors sm:pr-3",
          open ? "bg-black/[0.07]" : "hover:bg-black/[0.04]")}>
        <span aria-hidden="true" className="grid h-7 w-7 place-items-center rounded-full bg-gradient-to-b from-[#3d9bff] to-[#007aff] text-[11px] font-semibold text-white">
          {initials(user.name)}
        </span>
        <span className="hidden max-w-[12rem] truncate text-[13px] font-medium text-slate-700 sm:block">{context ?? user.name}</span>
      </button>
      {open && (
        <div className="absolute right-0 top-10 z-50 w-64 animate-pop-in overflow-hidden rounded-2xl bg-white/95 shadow-overlay backdrop-blur-xl">
          <div className="border-b border-black/[0.06] px-4 py-3">
            <div className="truncate text-[15px] font-semibold text-slate-900">{user.name}</div>
            <div className="truncate text-xs text-slate-500">{user.email ?? KIND_LABEL[user.kind]}</div>
            <div className="mt-1.5 inline-flex rounded-full bg-black/[0.05] px-2 py-0.5 text-[11px] font-medium text-slate-600">
              {KIND_LABEL[user.kind]}{user.station ? ` · ${user.station}` : ""}
            </div>
          </div>
          <div className="p-1.5">
            {user.kind === "controller" && (
              <Link to="/traveller" viewTransition onClick={() => setOpen(false)}
                className="flex items-center gap-2 rounded-xl px-2.5 py-2 text-sm text-slate-700 hover:bg-black/[0.04]">
                <Icon name="users" className="text-slate-400" />View as traveller
              </Link>
            )}
            <button type="button" onClick={signOut}
              className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-left text-sm font-medium text-[#d70015] hover:bg-[#ff3b30]/10">
              <Icon name="arrowRight" className="rotate-180" />Sign out
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
