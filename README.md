# AI Disruption Recovery & Asset Response Orchestrator

| Folder | What |
|---|---|
| `backend/` | FastAPI orchestrator: detection, impact, triage, recovery planning, controller approval, execution, live event stream. See `backend/README.md`. |
| `frontend/` | React UI with three panels: **Control room** (admin), **Staff** (incl. technician) and **Traveller**. |
| `db/schema.sql` | PostgreSQL schema for the planned move off the in-memory store (not wired in yet). |
| `docs/PLAN.md` | Plan and status. |

## Run locally

```bash
# Terminal 1: backend (Python 3.10+)
cd backend
python -m venv .venv && .venv/bin/pip install -r requirements.txt   # first time only
OPS_DATE=2026-11-28 .venv/bin/uvicorn app.main:app --port 8000

# Terminal 2: frontend (Node 20+)
cd frontend
npm install            # first time only
npm run dev            # http://localhost:5173  (proxies /api to :8000)
```

Open http://localhost:5173 and pick a role. To see the real-time flow, open the panels in separate tabs:
`/admin`, `/staff?role=ground_transport&station=MAN`, `/staff/technician`, `/traveller`.

## Demo script (about 5 minutes)

Scenarios run in time order because the simulation clock only moves forward.

0. **Control room → Simulator → Reset simulation** (start every rehearsal/demo from a clean day).
1. **Control room → Simulator** → run `rail_signal_failure` (09:40).
   An incident appears with a work order and a repair window, plus options A/B/C with confidence breakdowns.
2. Open the incident → **Recovery options** → compare → **Approve & execute**.
   Staff tabs receive their tasks instantly, and travellers get messages in their own language.
3. **Staff** tab: acknowledge a task. Customer-facing tasks unlock when their network tasks are acknowledged.
4. **Technician**: "Report new repair estimate" (e.g. 270 min).
   The system re-plans: plan v2 shows **what changed** and goes back to the controller.
5. **Traveller**: choose a traveller with messages, pick an alternative. The booking updates live.
6. Run `storm_hub` (13:00): a low-trust forecast stays on **watch** until live flight delays confirm it,
   then a P1 plan follows with crew-duty breaches covered by reserve crews.
7. Run `rail_restored`, then **Execution → Mark incident resolved**. **Audit trail** shows every step.

Optional AI reasoning: set `LLM_PROVIDER` and a key in `backend/.env` (see `backend/.env.example`).
Plans always appear instantly from the rules engine; the AI reviews them in the background (UI shows
"AI reviewing…" then "AI reviewed", and "AI"/"rules" tags per section). Without a key, or if the provider is
rate-limited or down, everything still works with rule-based reasoning.

Free tiers limit tokens per minute **per model**: one full demo run fits comfortably, but back-to-back runs can
exhaust Groq for a minute. Leave about a minute between a rehearsal and the real demo.

## Checks

```bash
cd backend && .venv/bin/python -m pytest -q     # 33 tests
cd frontend && npm run build                     # type-check + production build
cd frontend && npm run e2e                       # full demo walkthrough in Chrome (needs both servers running;
                                                 # CHROME_PATH=/path/to/chrome if not /usr/bin/google-chrome)
```
