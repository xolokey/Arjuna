// Signed-in user (session cookie set by the backend) and route guards.
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { Navigate, useLocation } from "react-router-dom";
import { ApiError, api, type User } from "./api";

interface AuthCtx {
  user: User | null;
  loading: boolean;
  login: (email: string, password: string) => Promise<User>;
  travellerLogin: (bookingRef: string, surname: string) => Promise<User>;
  logout: () => Promise<void>;
}

const Ctx = createContext<AuthCtx | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);

  // Bumped by every sign-in/out, so a slower /auth/me that was sent earlier can't overwrite a newer session.
  const gen = useRef(0);

  useEffect(() => {
    const at = gen.current;
    api.me().then((r) => { if (gen.current === at) setUser(r.user); })
      .catch(() => { if (gen.current === at) setUser(null); })
      .finally(() => setLoading(false));
    // Any 401 from the API (session expired / server restarted without SESSION_SECRET) signs the user out.
    const expired = () => { gen.current++; setUser(null); };
    window.addEventListener("auth:expired", expired);
    return () => window.removeEventListener("auth:expired", expired);
  }, []);

  const login = useCallback(async (email: string, password: string) => {
    const r = await api.login(email, password);
    gen.current++; setUser(r.user);
    return r.user;
  }, []);
  const travellerLogin = useCallback(async (bookingRef: string, surname: string) => {
    const r = await api.travellerLogin(bookingRef, surname);
    gen.current++; setUser(r.user);
    return r.user;
  }, []);
  const logout = useCallback(async () => {
    await api.logout().catch(() => {});
    gen.current++; setUser(null);
  }, []);

  return <Ctx.Provider value={{ user, loading, login, travellerLogin, logout }}>{children}</Ctx.Provider>;
}

export function useAuth(): AuthCtx {
  const c = useContext(Ctx);
  if (!c) throw new Error("useAuth outside AuthProvider");
  return c;
}

/** Where each kind of user starts after signing in. */
export function homeFor(u: User): string {
  switch (u.kind) {
    case "controller": return "/admin";
    case "technician": return "/staff/technician";
    case "traveller": return `/traveller/${u.passenger_id}`;
    default: return `/staff?role=${u.role}&station=${u.station ?? ""}`;
  }
}

export function initials(name: string): string {
  return name.replace(/[·@].*$/, "").split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join("").toUpperCase();
}

export function RequireAuth({ kinds, children }: { kinds: User["kind"][]; children: ReactNode }) {
  const { user, loading } = useAuth();
  const loc = useLocation();
  if (loading) return <FullPageLoader />;
  if (!user) return <Navigate to="/login" replace state={{ from: loc.pathname + loc.search }} />;
  if (!kinds.includes(user.kind)) return <Navigate to={homeFor(user)} replace />;
  return <>{children}</>;
}

export function FullPageLoader() {
  return (
    <div role="status" className="grid min-h-screen place-items-center">
      <span className="sr-only">Loading…</span>
      <span aria-hidden="true" className="h-7 w-7 animate-spin rounded-full border-[3px] border-slate-200 border-t-brand-600" />
    </div>
  );
}

export const isAuthError = (e: unknown) => e instanceof ApiError && (e.status === 401 || e.status === 403);
