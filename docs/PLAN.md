# AI Disruption Recovery & Asset Response Orchestrator — Implementation Plan

## 1. What we are building (one paragraph)

A multi-agent platform that watches weather, flight/train status and asset-health feeds,
detects a disruption, verifies it, computes its cascading impact (missed connections, crew
duty-time breaches, priority passengers), triages the underlying infrastructure fault
(work order + repair window), generates **≥2 recovery plans with trade-offs and confidence
scores**, and puts them in front of an **operations controller** for approval/override.
After approval it executes the plan: tasks to staff, personalised notifications to
travellers with **self-service rebooking**, and it **re-plans** when new information arrives.

## 2. Gap analysis — original brief vs. initial understanding

| Capability in brief | Initial understanding | Added in this plan |
|---|---|---|
| Detection from weather / status / asset feeds | ✅ | Severity (P1–P4) + detection confidence, corroboration across feeds |
| Cascading impact | ✅ (generic) | Concretely: missed connections (MCT), crew duty-time limits, priority pax (PRM, unaccompanied minors, medical, premium) |
| Recovery plan generation | ⚠️ "action plan" | Rebook / reroute / alternate mode, solved under **cost, seat inventory, transit rules** constraints; ≥2 options |
| Infrastructure fault triage | ❌ missing | Triage agent: probable cause, automated **work order**, **repair-window estimate** |
| Traveller notifications | ✅ | Personalised + multilingual + **self-service rebooking** (traveller picks from offered alternatives) |
| Dynamic re-planning | ⚠️ implied | Event-driven: new feed events on an open incident trigger re-analysis and a new plan version |
| Trade-off explanations + confidence | ❌ missing | Every option carries an explanation and a decomposed, explainable confidence score |
| Controller-in-the-loop | ✅ | Approve / approve-with-edits / override (pick other option) / reject / request re-analysis; audit log |
| Staff tasking | ✅ | Kept: crew/ground/maintenance tasks with acknowledgement |

## 3. Minimum demo scope (must work) → how we satisfy it

1. **Detect from simulated feed** — Scenario injector publishes a weather event (thunderstorm closes runway at hub) or asset-health event (signal failure on rail corridor).
2. **Show impacted flights/trains, passengers, crew** — Impact screen with three tables + summary counts + priority flags.
3. **≥2 recovery options with trade-offs + confidence** — Option cards side by side (cost, pax delayed, avg delay, constraint violations, confidence breakdown, LLM-written rationale).
4. **Controller approval → traveller notifications** — Approval screen; on approve, notifications fan out and appear in the Traveller Portal inbox.

Bonus we will target (in order): **work order + repair window** (cheap, fits the triage agent) → self-service rebooking → multilingual messages. Voice and vision agents are stretch goals only.

## 4. Architecture

```
            ┌──────────────────────── Feed Simulator / Adapters ────────────────────────┐
            │ weather (Open-Meteo + scripted overrides) │ flight/train status │ asset health │
            └───────────────┬───────────────────────────────────────────────────────────┘
                            ▼  events (in-process event bus)
┌───────────────────────────────────────────────────────────────────────────────────────────┐
│                          ORCHESTRATOR  (deterministic state machine)                       │
│  DETECTED → VERIFIED → ANALYZED → PLANS_READY → AWAITING_APPROVAL → EXECUTING → MONITORING → RESOLVED │
│                     ▲                                                     │                │
│                     └────────────── new event on open incident (RE-PLAN) ─┘                │
└──────┬───────────┬──────────────┬──────────────┬──────────────┬──────────────┬────────────┘
       ▼           ▼              ▼              ▼              ▼              ▼
  Detection    Impact         Infra Triage   Recovery       Comms          Execution
  Agent        Analyst        Agent          Planner        Agent          (tasks + notify)
  (LLM+rules)  (engine+LLM)   (LLM+MTTR tbl) (solver+LLM)   (LLM)          (deterministic)
       │           │              │              │              │
       └───────────┴──── tools over the Ops Data Store (SQLite) ┴──────────────┘
                                         │
                     FastAPI REST + SSE  │
              ┌──────────────────────────┴─────────────────────────┐
              ▼                                                    ▼
     Controller Console (React)                         Traveller Portal (React)
     incidents · impact · options · approve            inbox · self-service rebooking
```

### Key design principle: engines compute, agents reason and explain
Numbers that must be correct (who misses a connection, crew duty remaining, seats left, cost)
come from **deterministic Python engines** exposed to agents as tools. Claude decides *which*
strategies to try, interprets ambiguous signals, explains trade-offs and writes messages.
This keeps the demo reliable and makes confidence scores defensible.

### Why a code-orchestrated workflow (Claude API + tool use) rather than a hosted agent
The flow has a fixed shape with a hard human-approval gate and needs every state transition
audited. So the orchestrator is our own state machine; each stage calls Claude via the
Anthropic Python SDK (tool use + structured outputs with Pydantic via `messages.parse`).
Model: `claude-opus-5-5` with adaptive thinking; effort tuned per agent (higher for the
planner, lower for comms).

## 5. Agents

| Agent | Input | Tools | Output (Pydantic schema) |
|---|---|---|---|
| **Detection** | raw feed event | `get_recent_events`, `get_weather(location)`, `get_service_status(id)`, `get_asset(id)` | `DisruptionAssessment{type, location, affected_window, severity, detection_confidence, corroborating_sources, is_genuine}` |
| **Impact Analyst** | verified disruption | `find_affected_services`, `compute_missed_connections`, `check_crew_duty`, `list_priority_passengers` | `ImpactReport{services[], passengers[], crew[], missed_connections, duty_breaches, priority_counts, narrative}` |
| **Infra Triage** | asset-related disruption | `get_asset_history`, `lookup_mttr(fault_type)`, `create_work_order`, `check_crew_availability(maintenance)` | `TriageResult{probable_cause, work_order_id, repair_window{p50,p90}, confidence}` |
| **Recovery Planner** | impact + triage | `search_alternatives(pax_group)`, `check_inventory`, `validate_transit_rules`, `estimate_cost`, `score_plan` | `RecoveryOptions{options[≥2]{name, actions[], metrics, tradeoffs, confidence, confidence_breakdown}}` |
| **Comms** | approved plan | `get_passenger_profile` (language, channel, priority) | `Notification[]` per traveller / staff, personalised, in passenger's language |

Execution is **not** an LLM agent: it turns approved actions into ordered tasks, sends
notifications (mock channels), tracks acknowledgements and escalations.

## 6. Recovery options & constraints

Typical generated options:
- **A. Protect on own network** — rebook onto next departures; lowest cost, highest delay.
- **B. Reroute via alternate hub / partner** — faster, higher cost, uses partner inventory.
- **C. Alternate mode** — bus bridge / rail substitution for short sectors or rail corridor.
- (Optional) **D. Hold connections** — delay outbound to protect connecting pax; risks crew duty.

Constraints checked by `validate_transit_rules`: seat inventory per service, minimum
connection time, crew max flight-duty period / rest, priority pax must not be split from
companions, PRM needs accessible alternatives, cost ceiling.

### Confidence score (explainable, 0–1)
```
confidence = 0.30 * detection_confidence     (source corroboration, data freshness)
           + 0.35 * feasibility              (share of pax/crew actions passing all constraints)
           + 0.20 * estimate_certainty       (repair-window spread p90-p50, inventory slack)
           + 0.15 * model_assessment         (planner's self-rated robustness)
```
The breakdown is shown in the UI so the controller sees *why* an option is 0.82 vs 0.64.

## 7. Controller-in-the-loop

Controller actions on an incident: **Approve** option · **Approve with edits** (remove/modify
actions, e.g. exclude a flight) · **Override** (choose a lower-ranked option, reason required) ·
**Reject** · **Request re-analysis** (free-text note fed back to the planner).
Every decision is stored in an append-only `audit_log` (who, when, what, reason, plan version).
Unacknowledged P1 incidents escalate after a timeout (demo: 2 minutes).

## 8. Dynamic re-planning
Any new event that matches an open incident (same location/asset/services) creates a new
**plan version**: impact and options are recomputed, a diff vs. the current plan is shown, and
the controller re-approves. Example demo beat: repair window extends from 2h → 5h, so the
bus-bridge option overtakes "wait and rebook".

## 9. Data model (SQLite via SQLModel)
`stations/airports`, `services` (flight|train, origin, dest, sched/est times, status, capacity),
`bookings` (pax, itinerary legs), `passengers` (language, channel, priority flags),
`crew`, `crew_assignments` (duty start, max FDP), `assets` (type, location, health),
`asset_events`, `work_orders`, `incidents`, `impact_reports`, `recovery_plans` (versioned),
`plan_actions`, `approvals`/`audit_log`, `notifications`, `tasks`, `rebooking_offers`.

**Seed data** (deterministic generator): ~60 flights + ~25 trains over one day across
2 hubs, ~3,000 passengers (~15% connecting, ~5% priority), ~40 crew pairings, ~20 assets
(runways, signals, switches, ILS, jet bridges), fault-type MTTR table.

## 10. Demo scenarios (scripted, replayable)
1. **Storm at hub airport** — weather feed: thunderstorm, runway closed 14:00–17:00. Corroborated by flight status delays → impact → options A/B/C → approve B → notifications.
2. **Rail signal failure** — asset-health event: signal SIG-204 fault → triage (work order, repair window p50 2h / p90 4h) → bus bridge vs. hold-and-wait → approve → notify.
3. **Change mid-flight** — scenario 2 then "repair extended" event → re-plan → diff → re-approve.

## 11. Tech stack
- **Backend:** Python 3.12, FastAPI, SQLModel/SQLite, Pydantic v2, `anthropic` SDK, SSE for live updates.
- **Frontend:** React + Vite + TypeScript + Tailwind (Controller Console + Traveller Portal).
- **External:** Open-Meteo (no API key) for real weather; everything else simulated.
- **Testing:** pytest for engines (impact, constraints, scoring) — the deterministic core must be unit-tested; scenario tests that run the full pipeline with recorded LLM responses.

## 12. Repository layout
```
backend/
  app/
    main.py              # FastAPI app, routes, SSE
    config.py
    db.py  models.py     # SQLModel tables
    events/bus.py        # in-process pub/sub
    feeds/               # weather.py, status.py, asset_health.py, simulator.py, scenarios/*.yaml
    engines/             # impact.py, constraints.py, rebooking.py, cost.py, scoring.py, mttr.py
    agents/              # base.py (Claude client, tool loop), detection.py, impact.py,
                         # triage.py, planner.py, comms.py, prompts/
    orchestrator/        # state_machine.py, replanner.py
    execution/           # tasks.py, notifier.py (mock channels)
  seed/generate.py
  tests/
frontend/
  src/pages/             # Dashboard, IncidentDetail, Options, Approval, Execution, TravellerPortal
docs/PLAN.md
```

## 13. Build phases
| Phase | Deliverable | Done when |
|---|---|---|
| 0 | Repo scaffold, seed data generator, DB | `python seed/generate.py` produces a consistent day of ops |
| 1 | Feeds + simulator + event bus + Detection agent | Injecting scenario 1 creates a VERIFIED incident |
| 2 | Impact engine + Impact agent | API returns affected services/pax/crew for scenario 1 & 2 |
| 3 | Constraint/rebooking/cost/scoring engines + Recovery Planner | ≥2 scored options with trade-offs |
| 4 | Controller Console (dashboard, impact, options, approval) | **Minimum demo items 1–4 visible end-to-end in UI** |
| 5 | Comms agent + execution + Traveller Portal | Approve → personalised notifications in portal; staff tasks |
| 6 | Infra Triage (work order + repair window) | Scenario 2 shows work order and repair window |
| 7 | Dynamic re-planning + plan diff | Scenario 3 works |
| 8 | Self-service rebooking, multilingual, polish, demo script | Full rehearsal |
| Stretch | Voice agent, vision crowd-density agent | — |

## 14. Status (2026-11-27)
- **Backend phases 0–8 implemented** in `backend/` (see `backend/README.md`), 26 tests passing.
  The tests cover the minimum demo scope end-to-end, re-planning, self-service rebooking,
  guard-rails and the LLM fallback.
- **LLM:** a provider-agnostic layer (Gemini / OpenAI-compatible such as Groq, OpenRouter or Ollama).
  With no key, rule-based reasoning runs. Claude can be added as another provider.
- **Deferred:** React UI (Controller Console + Traveller Portal), voice and vision bonus agents.
  The API (REST + SSE + WebSocket) is the contract the UI will consume.
