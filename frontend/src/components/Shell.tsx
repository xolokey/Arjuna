import type { ReactNode } from "react";
import { Link, NavLink } from "react-router-dom";
import { cx, LiveDot } from "./ui";

export function Shell({ panel, accent, nav, who, children }: {
  panel: string; accent: string; nav?: { to: string; label: ReactNode; end?: boolean }[];
  who?: ReactNode; children: ReactNode;
}) {
  return (
    <div className="min-h-screen">
      <header className="sticky top-0 z-30 border-b border-slate-200 bg-white/90 backdrop-blur">
        <div className="mx-auto flex h-14 max-w-[1500px] items-center gap-6 px-4">
          <Link to="/" className="flex items-center gap-2 font-semibold">
            <span className={cx("grid h-7 w-7 place-items-center rounded-lg text-xs font-bold text-white", accent)}>DR</span>
            <span className="hidden sm:inline">Disruption Recovery</span>
            <span className="text-slate-400">/</span>
            <span className="text-slate-600">{panel}</span>
          </Link>
          <nav className="flex gap-1">
            {nav?.map((n) => (
              <NavLink key={n.to} to={n.to} end={n.end}
                className={({ isActive }) => cx("rounded-md px-3 py-1.5 text-sm",
                  isActive ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-100")}>
                {n.label}
              </NavLink>
            ))}
          </nav>
          <div className="ml-auto flex items-center gap-4">
            {who && <span className="text-sm text-slate-600">{who}</span>}
            <LiveDot />
            <Link to="/" className="text-xs text-slate-500 hover:text-slate-800">Switch role</Link>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-[1500px] p-4">{children}</main>
    </div>
  );
}
