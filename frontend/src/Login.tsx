// Sign-in: staff and controllers with email + password; travellers with booking reference + surname.
import { useEffect, useId, useState, type FormEvent, type ReactNode } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { api, type DemoAccounts, type User } from "./api";
import { homeFor, initials, useAuth } from "./auth";
import { Icon, Logo, cx, type IconName } from "./components/ui";

type Mode = "staff" | "traveller";

export default function Login() {
  const { user, login, travellerLogin } = useAuth();
  const nav = useNavigate();
  const loc = useLocation();
  const from = (loc.state as { from?: string } | null)?.from;
  const [mode, setMode] = useState<Mode>("staff");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [ref, setRef] = useState("");
  const [surname, setSurname] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [demo, setDemo] = useState<DemoAccounts | null>(null);
  const ids = { email: useId(), pw: useId(), ref: useId(), surname: useId(), err: useId() };

  useEffect(() => { api.demoAccounts().then(setDemo).catch(() => setDemo(null)); }, []);

  if (user) return <Navigate to={homeFor(user)} replace />;

  const go = (u: User) => {
    // Return to the page that asked for sign-in, if this user may see it.
    const target = from && from !== "/" && from.startsWith(homeFor(u).split("?")[0]) ? from : homeFor(u);
    nav(target, { replace: true, viewTransition: true });
  };

  async function run(fn: () => Promise<User>) {
    setBusy(true); setError(null);
    try { go(await fn()); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (mode === "staff") run(() => login(email, password));
    else run(() => travellerLogin(ref, surname));
  };

  return (
    <div className="min-h-screen">
      <div className="mx-auto flex min-h-screen max-w-6xl flex-col px-4 py-5 sm:px-6">
        <nav className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <Logo />
            <span className="flex flex-col leading-none">
              <span className="text-[15px] font-semibold tracking-tight text-slate-900">Disruption Recovery</span>
              <span className="mt-0.5 text-[10px] font-medium uppercase tracking-[0.14em] text-slate-400">Orchestrator</span>
            </span>
          </div>
        </nav>

        <div className="grid flex-1 items-center gap-10 py-8 lg:grid-cols-[1.1fr_1fr] lg:py-0">
          {/* ---------------------------------------------------------------- story */}
          <section className="animate-fade-in">
            <span className="inline-flex items-center gap-1.5 rounded-full bg-white px-3 py-1 text-[13px] font-medium text-brand-600 shadow-card">
              <Icon name="sparkle" className="h-3.5 w-3.5" />AI-assisted, human-approved
            </span>
            <h1 className="mt-4 text-4xl font-bold leading-[1.08] tracking-tight text-slate-900 sm:text-5xl">
              AI Disruption Recovery &amp;{" "}
              <span className="bg-gradient-to-r from-[#007aff] via-[#5856d6] to-[#af52de] bg-clip-text text-transparent">Asset Response</span>{" "}
              Orchestrator
            </h1>
            <p className="mt-4 max-w-xl text-lg leading-relaxed text-slate-500">
              Detect a disruption, weigh the recovery options and coordinate staff, field teams and travellers from one place.
            </p>
            <ul className="mt-7 space-y-3">
              <Feature icon="activity" title="Detect & corroborate" text="Feeds, telemetry and delays are cross-checked before a plan is raised." />
              <Feature icon="sparkle" title="Plan with AI review" text="Ranked options with confidence and trade-offs. Rules first, AI refines." />
              <Feature icon="zap" title="Execute & notify" text="Tasks, work orders and traveller messages go out the moment you approve." />
            </ul>
          </section>

          {/* ---------------------------------------------------------------- sign-in card */}
          <section aria-labelledby="signin-title" className="animate-pop-in rounded-3xl bg-white p-6 shadow-raised sm:p-8">
            <h2 id="signin-title" className="text-2xl font-bold tracking-tight text-slate-900">Sign in</h2>
            <p className="mt-1 text-sm text-slate-500">
              {mode === "staff" ? "Control room, staff and field teams." : "Manage your trip with your booking reference."}
            </p>

            <div className="mt-5 inline-flex w-full rounded-[10px] bg-slate-200/70 p-0.5">
              {(["staff", "traveller"] as Mode[]).map((m) => (
                <button key={m} type="button" aria-pressed={mode === m} onClick={() => { setMode(m); setError(null); }}
                  className={cx("flex-1 rounded-lg px-3 py-1.5 text-[13px] font-medium transition-all",
                    mode === m ? "bg-white text-slate-900 shadow-[0_1px_3px_rgb(0_0_0/0.1)]" : "text-slate-600 hover:text-slate-900")}>
                  {m === "staff" ? "Staff & control room" : "Traveller"}
                </button>
              ))}
            </div>

            <form onSubmit={submit} className="mt-5 space-y-4" aria-describedby={error ? ids.err : undefined} noValidate>
              {mode === "staff" ? (
                <>
                  <Field id={ids.email} label="Email">
                    <input id={ids.email} type="email" autoComplete="username" required value={email}
                      onChange={(e) => setEmail(e.target.value)} className="field w-full" placeholder="name@company.com" />
                  </Field>
                  <Field id={ids.pw} label="Password">
                    <input id={ids.pw} type="password" autoComplete="current-password" required value={password}
                      onChange={(e) => setPassword(e.target.value)} className="field w-full" />
                  </Field>
                </>
              ) : (
                <>
                  <Field id={ids.ref} label="Booking reference">
                    <input id={ids.ref} autoComplete="off" required value={ref} onChange={(e) => setRef(e.target.value.toUpperCase())}
                      className="field w-full font-mono uppercase tracking-wider" placeholder="B01234" />
                  </Field>
                  <Field id={ids.surname} label="Surname">
                    <input id={ids.surname} autoComplete="family-name" required value={surname}
                      onChange={(e) => setSurname(e.target.value)} className="field w-full" />
                  </Field>
                </>
              )}
              {error && (
                <p id={ids.err} role="alert" className="flex items-start gap-2 rounded-xl bg-[#ff3b30]/10 px-3 py-2 text-sm text-[#d70015]">
                  <Icon name="alert" className="mt-0.5" />{error}
                </p>
              )}
              <button type="submit" disabled={busy || (mode === "staff" ? !email || !password : !ref || !surname)}
                className="flex h-11 w-full items-center justify-center gap-2 rounded-full bg-brand-600 text-[15px] font-semibold text-white transition-[background-color,transform] hover:bg-brand-500 active:scale-[0.98] disabled:opacity-40">
                {busy && <span aria-hidden="true" className="h-4 w-4 animate-spin rounded-full border-2 border-white/40 border-t-white" />}
                Sign in
              </button>
            </form>

            {demo && (
              <div className="mt-6 border-t border-slate-200/70 pt-5">
                <div className="mb-2 flex items-baseline justify-between">
                  <span className="text-[13px] font-semibold text-slate-700">Demo accounts</span>
                  {mode === "staff" && <span className="text-xs text-slate-500">password <span className="font-mono">{demo.password}</span></span>}
                </div>
                <ul className="grid gap-1.5 sm:grid-cols-2">
                  {mode === "staff"
                    ? demo.staff.map((a) => (
                      <DemoChip key={a.email} label={a.name} sub={a.email} disabled={busy}
                        onClick={() => { setEmail(a.email); setPassword(demo.password); run(() => login(a.email, demo.password)); }} />
                    ))
                    : demo.travellers.map((t) => (
                      <DemoChip key={t.booking_ref} label={`${t.name} · ${t.language.toUpperCase()}`} sub={`${t.booking_ref} · ${t.route}`} disabled={busy}
                        onClick={() => { setRef(t.booking_ref); setSurname(t.surname); run(() => travellerLogin(t.booking_ref, t.surname)); }} />
                    ))}
                </ul>
              </div>
            )}
          </section>
        </div>

        <p className="pt-4 text-center text-xs text-slate-400">Times are shown in UTC on the simulated operations day</p>
      </div>
    </div>
  );
}

function Field({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  return (
    <div>
      <label htmlFor={id} className="mb-1.5 block text-[13px] font-medium text-slate-700">{label}</label>
      {children}
    </div>
  );
}

function Feature({ icon, title, text }: { icon: IconName; title: string; text: string }) {
  return (
    <li className="flex items-start gap-3">
      <span className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-brand-600 text-white"><Icon name={icon} /></span>
      <div>
        <div className="text-[15px] font-semibold text-slate-900">{title}</div>
        <p className="text-sm text-slate-500">{text}</p>
      </div>
    </li>
  );
}

function DemoChip({ label, sub, onClick, disabled }: { label: string; sub: string; onClick: () => void; disabled?: boolean }) {
  return (
    <li>
      <button type="button" onClick={onClick} disabled={disabled}
        className="flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left ring-1 ring-inset ring-slate-200 transition-colors hover:bg-slate-50 disabled:opacity-50">
        <span aria-hidden="true" className="grid h-7 w-7 shrink-0 place-items-center rounded-full bg-slate-100 text-[11px] font-semibold text-slate-600">
          {initials(label)}
        </span>
        <span className="min-w-0">
          <span className="block truncate text-[13px] font-medium text-slate-900">{label}</span>
          <span className="block truncate text-[11px] text-slate-500">{sub}</span>
        </span>
      </button>
    </li>
  );
}
