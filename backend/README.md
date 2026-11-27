# Disruption Recovery & Asset Response Orchestrator — backend

Real-time, event-driven backend (FastAPI). Detects disruptions from weather /
asset-health / service-status feeds, verifies them, analyses cascading impact,
triages infrastructure faults, generates scored recovery options, waits for a
controller decision, then executes: staff tasks, traveller notifications and
self-service rebooking. It re-plans when new information arrives.

The LLM is optional: deterministic engines produce every number, and the LLM
only adds judgement and explanations. If no key is set, or the provider fails
or hits rate limits, the rule-based reasoning takes over automatically.

## Run

```bash
cd backend
~/.pyenv/versions/3.12.13/bin/python -m venv .venv      # any Python >= 3.10
.venv/bin/pip install -r requirements.txt
cp .env.example .env                                      # optional: add an LLM key
.venv/bin/uvicorn app.main:app --reload --port 8000
.venv/bin/python -m pytest -q                             # 26 tests
```

Interactive API docs: http://localhost:8000/docs

## Demo walk-through (curl)

```bash
# Live event stream in a second terminal
curl -N localhost:8000/events/stream

# 1. Disruption from a simulated feed
curl -XPOST "localhost:8000/scenarios/storm_hub/run?wait=true"
curl localhost:8000/incidents                              # -> awaiting_approval
# 2. Impact: services, crew, passengers
curl localhost:8000/incidents/<ID>                         # plans[-1].impact, .options
curl "localhost:8000/incidents/<ID>/passengers?priority_only=true"
# 3. Options with trade-offs + confidence: plans[-1].options[*].{pros,cons,explanation,confidence}
# 4. Controller decision -> execution -> notifications
curl -XPOST localhost:8000/incidents/<ID>/decision -H 'content-type: application/json' \
     -d '{"type":"approve","controller":"alice"}'
curl "localhost:8000/incidents/<ID>/notifications?recipient_type=passenger"
curl localhost:8000/incidents/<ID>/tasks
curl localhost:8000/incidents/<ID>/audit
```

Rail + re-planning: run `rail_signal_failure`, approve, then run
`rail_repair_extended`. You get plan v2 with a `diff_from_previous` section,
and the incident goes back to `awaiting_approval`. Finish with `rail_restored`
and then a `resolve` decision.

Controller decisions: `approve` (recommended option), `override` (another
option, reason required), `reject` (reason required), `request_reanalysis`
(a note fed to the planner), `resolve`. `excluded_action_ids` removes
individual actions from an approved option.

## Scenarios

| name | shows |
|---|---|
| `storm_hub` | low-trust forecast → WATCH → corroborated by live delay → P1 plan; second weather source = corroboration, not a re-plan |
| `rail_signal_failure` | asset alarm → work order + repair window (p50/p90) → coach bridge vs. reroute vs. wait |
| `rail_repair_extended` | field-team ETA update → dynamic re-plan with diff |
| `rail_restored` | asset back in service |
| `false_alarm` | uncorroborated alert dismissed after `WATCH_TIMEOUT_S` |
| `runway_failure` | runway lost at hub, partial capacity |
| `jet_bridge` | low-criticality fault: work order only |

Real feeds can post `FeedEvent` JSON to `POST /feeds/events`.
`ENABLE_LIVE_WEATHER=true` polls Open-Meteo (free, no key) for all network cities.

## Architecture

```
feeds (simulator / Open-Meteo / POST /feeds/events)
   └─► Orchestrator worker (single writer, asyncio queue + lock, audit log, event bus)
         detection ─► LLM verify ─► triage (+work order) ─► impact ─► LLM narrative
         ─► recovery options A/B/C/D ─► validation ─► confidence ─► LLM trade-off review
         ─► AWAITING_APPROVAL ─(controller)─► execution ─► tasks + notifications + offers
   └─► EventBus ─► SSE /events/stream (Last-Event-ID replay) and WebSocket /ws
```

| module | responsibility |
|---|---|
| `engines/detection.py` | severity, capacity factor, source trust, cross-feed corroboration |
| `engines/impact.py` | re-slotting under reduced capacity, knock-on via aircraft/train-unit rotations, crew duty limits (sector-based), MCT missed connections, priority passengers |
| `engines/triage.py` | fault → probable cause, team, parts, MTTR p50/p90, work order |
| `engines/recovery.py` | A own network · B partner/air-rail · C rail/coach · D hold connections; seat inventory, MCT, party integrity, no unaccompanied minors on partner flights, accessible coaches for passengers with reduced mobility, reserve crews; cost model; independent `validate_option`; explainable confidence |
| `agents/reasoning.py` | LLM detection check, impact narrative, triage review, trade-off review, each with guard-rails |
| `agents/comms.py` | message templates in 5 languages (en/es/fr/de/hi); LLM rewrites are validated before use |
| `llm/client.py` | Gemini or any OpenAI-compatible endpoint; timeout, schema validation, retry, circuit breaker |
| `execution.py` | applies the plan, ordered staff tasks with dependencies, notifications, self-service offers |

Confidence = 0.30·detection + 0.35·feasibility + 0.20·estimate certainty + 0.15·model assessment.
Each component is returned in the response.

## Known limits

- State is held in memory. The audit log and incident snapshots persist to
  SQLite, but a restart regenerates the ops day and does not reload open incidents.
- One simulated ops day (UTC). Passengers who can't travel today are protected
  for "first service tomorrow" without searching tomorrow's schedule.
- Notification channels are mocked: messages are stored and shown as delivered.
