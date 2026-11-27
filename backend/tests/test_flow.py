"""End-to-end flows through the API (no LLM configured => rule-based reasoning)."""
from .conftest import only_incident, run


def test_health(client):
    h = client.get("/health").json()
    assert h["status"] == "ok"
    assert h["llm"]["provider"] == "none"
    assert 50 <= h["ops"]["services"] <= 100


def test_storm_minimum_demo_scope(client):
    run(client, "storm_hub")
    inc = only_incident(client)
    # 1. detected from a simulated weather feed, corroborated, planned
    assert inc["state"] == "awaiting_approval"
    assert inc["severity"] == "P1"
    full = client.get(f"/incidents/{inc['id']}").json()
    plan = full["plans"][-1]
    # 2. impacted services, passengers and crew
    s = plan["impact"]["summary"]
    assert s["flights_affected"] > 0 and s["pax_affected"] > 0 and s["crew_pairings_affected"] > 0
    assert s["services_cancelled"] > 0 and s["pax_missed_connection"] > 0
    pax = client.get(f"/incidents/{inc['id']}/passengers", params={"priority_only": True}).json()
    assert pax["total"] > 0
    # 3. >= 2 options with trade-offs and confidence
    opts = plan["options"]
    assert len(opts) >= 2
    for o in opts:
        assert 0 < o["confidence"]["total"] <= 1
        assert o["pros"] or o["cons"]
        assert o["explanation"]
        assert o["metrics"]["constraint_violations"] == 0
    # The weather corroboration from a second source did not create a re-plan.
    assert len(full["plans"]) == 1
    # 4. controller approval -> notifications to affected travellers
    r = client.post(f"/incidents/{inc['id']}/decision", json={"type": "approve", "controller": "alice"})
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "monitoring"
    notes = client.get(f"/incidents/{inc['id']}/notifications", params={"recipient_type": "passenger"}).json()
    assert notes["total"] == s["pax_affected"]
    tasks = client.get(f"/incidents/{inc['id']}/tasks").json()
    assert tasks and any(t["status"] == "sent" for t in tasks)
    audit = client.get(f"/incidents/{inc['id']}/audit").json()
    actions = [a["action"] for a in audit]
    assert "approve" in actions and "executed" in actions


def test_override_requires_reason_and_rejects_bad_requests(client):
    run(client, "storm_hub")
    inc = only_incident(client)
    plan = client.get(f"/incidents/{inc['id']}").json()["plans"][-1]
    other = next(o for o in plan["options"] if o["id"] != plan["recommended_option_id"])
    url = f"/incidents/{inc['id']}/decision"
    assert client.post(url, json={"type": "approve", "controller": "a", "option_id": other["id"]}).status_code == 409
    assert client.post(url, json={"type": "override", "controller": "a", "option_id": other["id"]}).status_code == 409
    assert client.post(url, json={"type": "reject", "controller": "a"}).status_code == 409
    assert client.post(url, json={"type": "approve", "controller": "a",
                                  "excluded_action_ids": ["nope"]}).status_code == 409
    r = client.post(url, json={"type": "override", "controller": "a", "option_id": other["id"],
                               "reason": "partner desk unavailable"})
    assert r.status_code == 200, r.text
    assert r.json()["approved_option_id"] == other["id"]
    # Decisions are not repeatable once executed.
    assert client.post(url, json={"type": "approve", "controller": "a"}).status_code == 409


def test_reject_and_reanalysis(client):
    run(client, "storm_hub")
    inc = only_incident(client)
    url = f"/incidents/{inc['id']}/decision"
    r = client.post(url, json={"type": "request_reanalysis", "controller": "bob",
                               "reason": "prefer keeping passengers on own network"})
    assert r.status_code == 200
    full = client.get(f"/incidents/{inc['id']}").json()
    assert len(full["plans"]) == 2 and full["plans"][-1]["controller_note"]
    r = client.post(url, json={"type": "reject", "controller": "bob", "reason": "handled manually"})
    assert r.json()["state"] == "rejected"


def test_rail_failure_work_order_replan_and_self_service(client):
    run(client, "rail_signal_failure")
    inc = only_incident(client)
    full = client.get(f"/incidents/{inc['id']}").json()
    plan = full["plans"][-1]
    wo = plan["work_order"]
    assert wo and wo["repair_p50_min"] > 0 and wo["repair_p90_min"] >= wo["repair_p50_min"]
    assert any(a["type"] == "dispatch_maintenance" for a in plan["options"][0]["actions"])
    r = client.post(f"/incidents/{inc['id']}/decision", json={"type": "approve", "controller": "carol"})
    assert r.status_code == 200, r.text
    assert client.get("/ops/assets").json()  # sanity
    assert any(w["status"] == "dispatched" for w in client.get("/ops/work-orders").json())

    # Dynamic re-planning: repair extended while monitoring.
    run(client, "rail_repair_extended")
    full = client.get(f"/incidents/{inc['id']}").json()
    assert full["state"] == "awaiting_approval"
    assert len(full["plans"]) == 2
    diff = full["plans"][-1]["diff_from_previous"]
    assert diff["window_end"]["new"] > diff["window_end"]["old"]
    assert full["replan_pending"] is True

    # Self-service rebooking for a traveller who received offers.
    notes = client.get(f"/incidents/{inc['id']}/notifications", params={"recipient_type": "passenger",
                                                                         "limit": 1000}).json()["items"]
    with_offers = [n for n in notes if n["offer_ids"]]
    assert with_offers
    pid = with_offers[0]["recipient_id"]
    offers = [o for o in client.get(f"/travellers/{pid}/offers").json() if o["status"] == "open"
              and o["seats_available"] > 0]
    assert offers
    r = client.post(f"/offers/{offers[0]['id']}/accept")
    assert r.status_code == 200, r.text
    trav = client.get(f"/travellers/{pid}").json()
    assert any(b["status"] == "self_rebooked" for b in trav["bookings"])
    # Second accept of an expired sibling offer is refused.
    others = [o for o in client.get(f"/travellers/{pid}/offers").json() if o["id"] != offers[0]["id"]]
    if others:
        assert client.post(f"/offers/{others[0]['id']}/accept").status_code == 409

    # Approve v2 then asset restored -> resolve.
    assert client.post(f"/incidents/{inc['id']}/decision",
                       json={"type": "approve", "controller": "carol"}).status_code == 200
    run(client, "rail_restored")
    r = client.post(f"/incidents/{inc['id']}/decision", json={"type": "resolve", "controller": "carol"})
    assert r.json()["state"] == "resolved"


def test_false_alarm_stays_on_watch(client):
    run(client, "false_alarm")
    inc = only_incident(client)
    assert inc["state"] == "watch"
    assert inc["plan_versions"] == 0


def test_jet_bridge_is_dismissed_with_work_order(client):
    run(client, "jet_bridge")
    inc = only_incident(client)
    assert inc["state"] == "dismissed"
    assert any(w["asset_id"] == "JB-LON-A12" for w in client.get("/ops/work-orders").json())


def test_tasks_dependencies(client):
    run(client, "storm_hub")
    inc = only_incident(client)
    client.post(f"/incidents/{inc['id']}/decision", json={"type": "approve", "controller": "alice"})
    tasks = client.get(f"/incidents/{inc['id']}/tasks").json()
    blocked = [t for t in tasks if t["status"] == "blocked"]
    if blocked:
        dep = blocked[0]["depends_on"][0]
        assert client.post(f"/tasks/{blocked[0]['id']}/ack").status_code == 409
        for d in blocked[0]["depends_on"]:
            assert client.post(f"/tasks/{d}/ack").status_code == 200
        tasks = {t["id"]: t for t in client.get(f"/incidents/{inc['id']}/tasks").json()}
        assert tasks[blocked[0]["id"]]["status"] == "sent"
        assert tasks[dep]["status"] == "acknowledged"


def test_sse_stream_replays_history(client):
    run(client, "jet_bridge")
    with client.stream("GET", "/events/stream", headers={"Last-Event-ID": "0"}) as r:
        assert r.status_code == 200
        seen = ""
        for line in r.iter_lines():
            seen += line + "\n"
            if "incident.state" in seen:
                break
    assert "feed.event" in seen and "incident.state" in seen


def test_custom_feed_event_ingest(client):
    r = client.post("/feeds/events", json={"kind": "service_status", "source": "ops-status",
                                           "service_id": "AX100", "reported_status": "cancelled",
                                           "received_at": "2026-11-28T05:30:00Z"})
    assert r.status_code == 202
    client.post("/scenarios/jet_bridge/run", params={"speed": 100, "wait": True})  # drains queue
    incs = client.get("/incidents").json()
    svc = [i for i in incs if i["title"].startswith("Service disruption")]
    assert svc and svc[0]["state"] == "awaiting_approval"


def test_technician_endpoints_trigger_replan(client):
    run(client, "rail_signal_failure")
    inc = only_incident(client)
    assert client.post(f"/incidents/{inc['id']}/decision", json={"type": "approve", "controller": "c"}).status_code == 200
    wo = client.get("/ops/work-orders").json()[0]
    assert client.post(f"/work-orders/{wo['id']}/start").json()["status"] == "in_progress"
    r = client.post(f"/work-orders/{wo['id']}/repair-update", json={"eta_minutes": 300, "note": "cable"})
    assert r.status_code == 202, r.text
    client.post("/scenarios/jet_bridge/run", params={"speed": 100, "wait": True})  # drain queue
    full = client.get(f"/incidents/{inc['id']}").json()
    assert len(full["plans"]) == 2 and full["state"] == "awaiting_approval"
    assert client.post(f"/work-orders/{wo['id']}/restore").status_code == 202


def test_staff_queue_and_traveller_directory(client):
    run(client, "storm_hub")
    inc = only_incident(client)
    client.post(f"/incidents/{inc['id']}/decision", json={"type": "approve", "controller": "c"})
    roles = client.get("/staff/roles").json()
    assert roles["open_task_counts"]
    key = next(iter(roles["open_task_counts"]))
    role, station = key.split("@")
    tasks = client.get("/tasks", params={"role": role, "station": station}).json()
    assert tasks and all(t["role"] == role for t in tasks)
    travellers = client.get("/travellers").json()
    assert travellers and travellers[0]["messages"] >= 1
    assert client.get("/travellers", params={"q": travellers[0]["id"]}).json()[0]["id"] == travellers[0]["id"]


def test_reset_gives_a_clean_repeatable_ops_day(client):
    run(client, "storm_hub")
    inc = only_incident(client)
    client.post(f"/incidents/{inc['id']}/decision", json={"type": "approve", "controller": "a"})
    first = client.get(f"/incidents/{inc['id']}").json()["plans"][0]["impact"]["summary"]
    assert client.get("/ops/services", params={"status": "cancelled"}).json()

    r = client.post("/simulation/reset")
    assert r.status_code == 200 and r.json()["incidents_cleared"] == 1
    assert client.get("/incidents").json() == []
    assert client.get("/ops/services", params={"status": "cancelled"}).json() == []
    assert client.get("/ops/work-orders").json() == []
    assert client.get("/health").json()["sim_clock"] is None
    assert not [t for t in client.get("/tasks").json()]

    # Same scenario again produces the same impact (deterministic, nothing left over).
    run(client, "storm_hub")
    inc2 = only_incident(client)
    assert inc2["id"] != inc["id"]
    again = client.get(f"/incidents/{inc2['id']}").json()["plans"][0]["impact"]["summary"]
    assert again == first
