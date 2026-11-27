from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.store import OpsStore

OPS_DATE = date(2026, 11, 28)


@pytest.fixture
def store() -> OpsStore:
    return OpsStore(OPS_DATE)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(ops_date=OPS_DATE, db_path=str(tmp_path / "test.db"), llm_provider="none", auth_required=False,
                    _env_file=None)  # type: ignore[call-arg]


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as c:
        yield c


def run(client, name: str) -> None:
    r = client.post(f"/scenarios/{name}/run", params={"speed": 100, "wait": True})
    assert r.status_code == 202, r.text


def only_incident(client, state=None):
    incs = client.get("/incidents", params={"state": state} if state else None).json()
    assert len(incs) == 1, incs
    return incs[0]
