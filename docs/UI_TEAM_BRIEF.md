# Brief for the UI enhancement team

Copy everything below the line into your assistant / ticket.

---

You are improving the **frontend UI** of the "AI Disruption Recovery & Asset Response Orchestrator"
(repo `xolokey/Arjuna`, folder `frontend/`: React 19 + Vite + TypeScript + Tailwind v4 + React Router).
The app already works end to end and is used for a live demo. Your job is **visual and usability
improvement only**. The current flow and behaviour must stay exactly as they are.

## Scope

**You may:** restyle components, improve layout, spacing, typography, icons, charts, empty/loading
states, responsiveness, accessibility (labels, focus, contrast), and add purely presentational components.

**You must not:**
- Change anything in `backend/` (the API is the contract; ask the backend owner if you need a new field).
- Change, remove or rename routes, API calls, request bodies, or live event handling.
- Replace the live event stream with polling, or add extra fetch loops.
- Add **dark mode** (explicitly out of scope).
- Add new heavy dependencies (UI kits, state libraries) without agreement. Tailwind is the styling system.
- Commit `backend/.env` or any API key.

## How the app works (keep this intact)

- Sign-in at `/login` (staff/controller email + password, traveller booking reference + surname); `/` sends each
  signed-in user to their own workspace and every route is guarded by role. Three panels:
  - **Control room**: `/admin` (incident board), `/admin/incidents/:id` (tabs: Situation, Impact,
    Recovery options, Execution, Audit trail), `/admin/simulator` (scenarios, reset, live event stream, system status).
  - **Staff**: `/staff?role=<role>&station=<code>` (task queue), `/staff/technician` (work orders).
  - **Traveller**: `/traveller` (picker), `/traveller/:pid` (trip, alternatives, messages).
- All data comes from `src/api.ts` (`/api/*`, proxied to the backend on :8000). Types are in `src/types.ts`.
- Real-time updates come from **one** shared Server-Sent Events connection in `src/live.tsx`
  (`LiveProvider`, `useLiveEvent`, `useResource`). Screens refetch when matching events arrive; there is
  no polling. Keep `useResource(..., refreshOn)` on every screen that shows live data.
- The live event types the UI listens to (do not remove any): `feed.event`, `incident.detected`,
  `incident.watch`, `incident.state`, `incident.corroborated`, `incident.replan`, `incident.escalated`,
  `incident.asset_restored`, `plan.proposed`, `plan.executed`, `plan.enriched`, `work_order.created`,
  `work_order.updated`, `task.sent`, `task.updated`, `task.escalated`, `notifications.sent`,
  `offer.accepted`, `error`, `system.reset`.
- On `system.reset`, every open tab reloads (incident pages go to `/admin`). Keep this behaviour.

## Behaviour that must not change

1. **Plans appear instantly; AI fills in later.** A plan shows immediately with a "rules" source; when the
   background AI review finishes, sections switch to "AI". Keep the **"AI reviewing…" / "AI reviewed" /
   "AI review partial"** status, the per-section **AI / rules** tags, and the amber **AI advisory** banner
   (advisory only, never auto-applied). Never block or hide the plan while the AI is reviewing.
2. **Controller decisions** (Recovery options tab): selecting a non-recommended option turns Approve into
   **Override**, which requires a reason; **Reject** requires a reason; **Ask for re-analysis** takes a note;
   unticking an action excludes it. Decisions only apply to the **latest plan version** and only when the
   incident is `awaiting_approval`. Show backend error messages (HTTP 409) to the user; don't hide them.
3. **Options must keep showing**: confidence total and its 4 components with weights (detection 30%,
   feasibility 35%, estimate certainty 20%, robustness 15%), pros/cons, explanation, key metrics (rebooked,
   stranded, average delay, cost, priority travellers protected, crew breaches covered), recommended/approved badges.
4. **Plan versions & re-planning**: version switcher (v1, v2, …), automatic jump to the newest version,
   the "What changed in vN" panel, and the older-version warning.
5. **Staff tasks**: blocked tasks show what they wait for; Acknowledge / Mark done; escalated tasks highlighted;
   new tasks appear live without reload.
6. **Technician**: Start work, **Report new repair estimate** (minutes + note) which triggers re-planning,
   **Asset restored**.
7. **Traveller**: UI labels are translated for en/es/fr/de/hi (see `T` in `TravellerHome.tsx`); message
   bodies come localised from the backend; alternatives show seats left; choosing one updates the booking
   (status "self rebooked"); "seats no longer available" errors are shown. Keep it mobile-friendly.
8. Times are shown in **UTC** on the simulated ops day (`hhmm()` helper). Keep that convention.

## Text and elements the automated demo test relies on

`frontend/e2e/demo.mjs` drives the real UI. If you change any of these, update the test in the same
change and make sure it still passes:

- Buttons (accessible names): `Run`, `Reset simulation`, `Reset`, `Approve & execute …`, `Situation`,
  `Recovery options …`, `Execution`, `Audit trail`, `v2` (plan version), `Acknowledge`,
  `Report new repair estimate`, `Send update`, `Mark incident resolved`, `Resolve`,
  traveller choose button (`Choose this` / `Elegir` / `Choisir` / `Auswählen` / `यह चुनें`).
- Visible text: `Needs your decision`, `AI reviewing`, `Confidence`, `Travellers notified`,
  `What changed in v2`, `No tasks for`, `acknowledged`, `Estimate sent`, `self rebooked`, `resolved`,
  `plan proposed` (audit trail), and the event names `plan.proposed` / `incident.watch` in the simulator stream.
- Sign-in: inputs labelled `Email`, `Password`, `Booking reference`, `Surname`; buttons `Sign in`, `Traveller`
  (login mode switch) and the header account button whose name starts with `Account:`.
- Structure: scenario rows are `<li>` containing the scenario name and a Run button; incident links are
  `<a href="/admin/incidents/...">`; the repair-estimate dialog has one `input[type=number]` and one `textarea`.

## Definition of done (run all three before every merge)

```bash
cd backend && .venv/bin/uvicorn app.main:app --port 8000      # terminal 1
cd frontend && npm run dev                                      # terminal 2
cd frontend && npm run build                                    # type-check + build must pass
cd frontend && npm run e2e                                      # must print "ALL 15 STEPS PASSED"
```

Also click through the README demo script once (start with **Simulator → Reset simulation**), with the
Control room, a Staff tab and a Traveller tab open side by side, and confirm updates still arrive live.

Work on a feature branch and open a pull request; do not push directly to `main`.
