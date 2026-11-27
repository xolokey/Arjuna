"""Sign-in and per-role access (SQLite fallback, auth on)."""
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

from .conftest import OPS_DATE

PW = "demo1234"


@pytest.fixture
def app_settings(tmp_path) -> Settings:
    return Settings(ops_date=OPS_DATE, db_path=str(tmp_path / "auth.db"), llm_provider="none",
                    auth_required=True, session_secret="test-secret", demo_password=PW,
                    _env_file=None)  # type: ignore[call-arg]


@pytest.fixture
def anon(app_settings):
    with TestClient(create_app(app_settings)) as c:
        yield c


def login(c: TestClient, email: str, password: str = PW):
    return c.post("/auth/login", json={"email": email, "password": password})


def test_login_and_me(anon):
    assert anon.get("/auth/me").json()["user"] is None
    assert login(anon, "controller@demo.local", "wrong").status_code == 401
    assert login(anon, "nobody@demo.local").status_code == 401
    r = login(anon, "Controller@Demo.local")
    assert r.status_code == 200, r.text
    me = anon.get("/auth/me").json()["user"]
    assert me["kind"] == "controller" and me["station"] == "LON"
    anon.post("/auth/logout")
    assert anon.get("/auth/me").json()["user"] is None


def test_protected_routes_need_a_session(anon):
    for path in ["/incidents", "/scenarios", "/tasks", "/ops/work-orders", "/events/recent"]:
        assert anon.get(path).status_code == 401, path
    assert anon.post("/simulation/reset").status_code == 401
    assert anon.get("/health").status_code == 200          # public


def test_staff_only_see_their_own_queue(anon):
    login(anon, "controller@demo.local")
    anon.post("/scenarios/rail_signal_failure/run", params={"speed": 100, "wait": True})
    inc = anon.get("/incidents").json()[0]
    assert anon.post(f"/incidents/{inc['id']}/decision", json={"type": "approve", "controller": "spoofed"}).status_code == 200
    audit = anon.get(f"/incidents/{inc['id']}/audit").json()
    assert any(a["actor"] == "controller:Duty controller" for a in audit)   # identity from the session
    anon.post("/auth/logout")

    assert login(anon, "ground_transport.man@demo.local").status_code == 200
    assert anon.get("/incidents").status_code == 403
    mine = anon.get("/tasks", params={"role": "customer_service", "station": "LON"}).json()  # ignored params
    assert mine and all(t["role"] == "ground_transport" and t["station"] == "MAN" for t in mine)
    assert anon.post(f"/tasks/{mine[0]['id']}/ack").status_code == 200
    anon.post("/auth/logout")

    login(anon, "controller@demo.local")
    other = next(t for t in anon.get("/tasks").json() if (t["role"], t["station"]) != ("ground_transport", "MAN"))
    anon.post("/auth/logout")
    login(anon, "ground_transport.man@demo.local")
    assert anon.post(f"/tasks/{other['id']}/ack").status_code == 403


def test_traveller_sign_in_and_own_trip_only(anon):
    demo = anon.get("/auth/demo-accounts").json()
    t = demo["travellers"][0]
    assert anon.post("/auth/traveller-login", json={"booking_ref": t["booking_ref"], "surname": "Nobody"}).status_code == 401
    r = anon.post("/auth/traveller-login", json={"booking_ref": t["booking_ref"].lower(), "surname": t["surname"].upper()})
    assert r.status_code == 200, r.text
    pid = r.json()["user"]["passenger_id"]
    assert anon.get(f"/travellers/{pid}").status_code == 200
    assert anon.get("/travellers/P00001" if pid != "P00001" else "/travellers/P00002").status_code == 403
    assert anon.get("/incidents").status_code == 403
    assert anon.get("/tasks").status_code == 403


def test_technician_can_work_orders_not_decisions(anon):
    login(anon, "technician@demo.local")
    assert anon.get("/ops/work-orders").status_code == 200
    assert anon.get("/incidents").status_code == 403
    assert anon.get("/tasks").status_code == 200   # their maintenance-control queue
