import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import "./index.css";
import { LiveProvider } from "./live";
import SignIn from "./SignIn";
import AdminLayout from "./admin/AdminLayout";
import IncidentBoard from "./admin/IncidentBoard";
import IncidentDetail from "./admin/IncidentDetail";
import Simulator from "./admin/Simulator";
import StaffQueue from "./staff/StaffQueue";
import Technician from "./staff/Technician";
import TravellerPicker from "./traveller/TravellerPicker";
import TravellerHome from "./traveller/TravellerHome";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <LiveProvider>
      <BrowserRouter>
        <Routes>
          <Route path="/" element={<SignIn />} />
          <Route path="/admin" element={<AdminLayout />}>
            <Route index element={<IncidentBoard />} />
            <Route path="incidents/:id" element={<IncidentDetail />} />
            <Route path="simulator" element={<Simulator />} />
          </Route>
          <Route path="/staff" element={<StaffQueue />} />
          <Route path="/staff/technician" element={<Technician />} />
          <Route path="/traveller" element={<TravellerPicker />} />
          <Route path="/traveller/:pid" element={<TravellerHome />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </BrowserRouter>
    </LiveProvider>
  </StrictMode>,
);
