import pytest
from fastapi.testclient import TestClient
from cutover.app import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_HOME", str(tmp_path))
    with TestClient(create_app(tmp_path), base_url="http://localhost") as c:
        yield c


def test_work_api_is_local_only(client):
    assert client.get("/api/work/jobs").json() == []
    path = "/api/work/jobs"
    assert client.post(path, json={}, headers={"Origin": "https://outside.test"}).status_code == 403
    assert client.post(path, json={"channel": "unknown"}).status_code == 422
    assert client.get(path + "/unknown").status_code == 404
    r = client.post(path, json={"channel": "sales", "brief": "Find customers", "topic": "ai"})
    assert r.status_code == 202
    assert client.get(path + "/" + r.json()["id"]).json()["channel"] == "sales"


def test_offline_planning_does_not_queue(client):
    assert client.post("/api/work/plan", json={"brief": "Summarize open tickets"}).status_code == 503
    assert not client.get("/api/work/jobs").json()


def test_memory_errors_do_not_reveal_settings(client):
    assert client.get("/api/work/memory/token").status_code == 422
    r = client.get("/api/work/memory/general")
    assert r.status_code == 503 and "connections.json" not in r.text
