"""PostgreSQL write-through + reload. Runs only when TEST_DATABASE_URL points at a disposable database
(it drops and recreates the `orchestrator` schema), e.g.:
    TEST_DATABASE_URL=postgresql://postgres:arjuna@127.0.0.1:55432/arjuna pytest tests/test_persistence_pg.py
"""
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

from .conftest import OPS_DATE, run

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")


def settings(tmp_path) -> Settings:
    return Settings(ops_date=OPS_DATE, database_url=URL, db_path=str(tmp_path / "x.db"), llm_provider="none",
                    auth_required=False, _env_file=None)  # type: ignore[call-arg]


def sql(q: str, *a):
    with psycopg.connect(URL, autocommit=True) as c:
        c.execute("SET search_path TO orchestrator")
        return c.execute(q, a).fetchall()


@pytest.fixture(scope="module", autouse=True)
def fresh_schema():
    with psycopg.connect(URL, autocommit=True) as c:
        c.execute("DROP SCHEMA IF EXISTS orchestrator CASCADE")
    yield


def snapshot(c: TestClient) -> dict:
    incs = c.get("/incidents").json()
    inc = incs[0]
    pid = c.get(f"/incidents/{inc['id']}/notifications", params={"recipient_type": "passenger", "limit": 1}).json()["items"][0]["recipient_id"]
    return {
        "incidents": [(i["id"], i["state"], i["plan_versions"]) for i in incs],
        "tasks": sorted((t["id"], t["status"]) for t in c.get("/tasks").json()),
        "notif_total": c.get(f"/incidents/{inc['id']}/notifications").json()["total"],
        "audit": [(a["actor"], a["action"]) for a in c.get(f"/incidents/{inc['id']}/audit").json()],
        "traveller": c.get(f"/travellers/{pid}").json(),
        "offers": sorted(c.get(f"/travellers/{pid}/offers").json(), key=lambda o: o["id"]),
        "wos": sorted((w["id"], w["status"]) for w in c.get("/ops/work-orders").json()),
        "sim_clock": c.get("/health").json()["sim_clock"],
    }


def test_write_through_and_resume_after_restart(tmp_path):
    s = settings(tmp_path)
    with TestClient(create_app(s)) as c:
        assert c.get("/health").json()["persistence"]["backend"] == "postgres"
        run(c, "rail_signal_failure")
        inc = c.get("/incidents").json()[0]
        assert c.post(f"/incidents/{inc['id']}/decision", json={"type": "approve", "controller": "t"}).status_code == 200
        task = next(t for t in c.get("/tasks").json() if t["status"] == "sent")
        assert c.post(f"/tasks/{task['id']}/ack").status_code == 200
        before = snapshot(c)
    # Shutdown flushed everything: the normalized tables hold the run.
    assert sql("SELECT state FROM incidents WHERE id=%s", inc["id"])[0][0] == "monitoring"
    assert sql("SELECT count(*) FROM notifications WHERE incident_id=%s",
               inc["id"])[0][0] == before["notif_total"]
    assert sql("SELECT count(*) FROM decisions WHERE incident_id=%s AND type='approve'", inc["id"])[0][0] == 1
    assert sql("SELECT count(*) FROM recovery_options WHERE incident_id=%s", inc["id"])[0][0] >= 2
    assert sql("SELECT status FROM tasks WHERE id=%s", task["id"])[0][0] == "acknowledged"
    # Seats: the DB trigger-maintained count matches the engine's view.
    over = sql("SELECT count(*) FROM services WHERE booked > capacity")[0][0]
    assert over == 0

    with TestClient(create_app(s)) as c2:
        after = snapshot(c2)
        assert after == before
        # The resumed app keeps working: acknowledge another task, then re-plan via a repair update.
        nxt = next((t for t in c2.get("/tasks").json() if t["status"] == "sent"), None)
        if nxt:
            assert c2.post(f"/tasks/{nxt['id']}/ack").status_code == 200
        wo = c2.get("/ops/work-orders").json()[0]
        assert c2.post(f"/work-orders/{wo['id']}/repair-update", json={"eta_minutes": 270}).status_code == 202


def test_reset_starts_a_new_run_and_keeps_history(tmp_path):
    s = settings(tmp_path)
    with TestClient(create_app(s)) as c:
        old = [i["id"] for i in c.get("/incidents").json()]
        assert old
        assert c.post("/simulation/reset").status_code == 200
        assert c.get("/incidents").json() == []
    assert sql("SELECT count(*) FROM audit_log WHERE incident_id = ANY(%s)", old)[0][0] > 0   # history kept
    assert sql("SELECT count(*) FROM bookings WHERE status <> 'confirmed'")[0][0] == 0
    with TestClient(create_app(s)) as c2:
        assert c2.get("/incidents").json() == []       # only the current run is loaded
        assert c2.get("/health").json()["persistence"]["run_id"] >= 2
