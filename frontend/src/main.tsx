import { StrictMode, Suspense, lazy, useEffect } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import "./index.css";
import { AuthProvider, FullPageLoader, RequireAuth, homeFor, useAuth } from "./auth";
import { LiveProvider } from "./live";
import Login from "./Login";

// Route-level code splitting: each workspace loads only when needed, and the signed-in user's
// screens are prefetched in the background right after sign-in (see Prefetch below).
const load = {
  admin: () => import("./admin/AdminLayout"),
  board: () => import("./admin/IncidentBoard"),
  incident: () => import("./admin/IncidentDetail"),
  simulator: () => import("./admin/Simulator"),
  staff: () => import("./staff/StaffQueue"),
  technician: () => import("./staff/Technician"),
  picker: () => import("./traveller/TravellerPicker"),
  traveller: () => import("./traveller/TravellerHome"),
};
const AdminLayout = lazy(load.admin);
const IncidentBoard = lazy(load.board);
const IncidentDetail = lazy(load.incident);
const Simulator = lazy(load.simulator);
const StaffQueue = lazy(load.staff);
const Technician = lazy(load.technician);
const TravellerPicker = lazy(load.picker);
const TravellerHome = lazy(load.traveller);

const PREFETCH: Record<string, (keyof typeof load)[]> = {
  controller: ["admin", "board", "incident", "simulator", "picker", "traveller", "staff"],
  staff: ["staff"], technician: ["technician", "staff"], traveller: ["traveller"],
};

function Prefetch() {
  const { user } = useAuth();
  useEffect(() => {
    if (!user) return;
    const go = () => PREFETCH[user.kind]?.forEach((k) => load[k]().catch(() => {}));
    const w = window as Window & { requestIdleCallback?: (cb: () => void) => number };
    if (w.requestIdleCallback) w.requestIdleCallback(go); else window.setTimeout(go, 300);
  }, [user]);
  return null;
}

function Home() {
  const { user, loading } = useAuth();
  if (loading) return <FullPageLoader />;
  return <Navigate to={user ? homeFor(user) : "/login"} replace />;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <AuthProvider>
        <LiveProvider>
          <Prefetch />
          <Suspense fallback={<FullPageLoader />}>
            <Routes>
              <Route path="/" element={<Home />} />
              <Route path="/login" element={<Login />} />
              <Route path="/admin" element={<RequireAuth kinds={["controller"]}><AdminLayout /></RequireAuth>}>
                <Route index element={<IncidentBoard />} />
                <Route path="incidents/:id" element={<IncidentDetail />} />
                <Route path="simulator" element={<Simulator />} />
              </Route>
              <Route path="/staff" element={<RequireAuth kinds={["staff", "technician", "controller"]}><StaffQueue /></RequireAuth>} />
              <Route path="/staff/technician" element={<RequireAuth kinds={["technician", "controller"]}><Technician /></RequireAuth>} />
              <Route path="/traveller" element={<RequireAuth kinds={["controller"]}><TravellerPicker /></RequireAuth>} />
              <Route path="/traveller/:pid" element={<RequireAuth kinds={["traveller", "controller"]}><TravellerHome /></RequireAuth>} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </Suspense>
        </LiveProvider>
      </AuthProvider>
    </BrowserRouter>
  </StrictMode>,
);
