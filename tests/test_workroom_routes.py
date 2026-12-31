from workspace_login import login
import pytest
from fastapi.testclient import TestClient
from cutover.app import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_HOME", str(tmp_path))
    with TestClient(create_app(tmp_path), base_url="http://localhost") as c:
        login(c, tmp_path)
        yield c


def test_work_api_is_local_only(client):
    assert client.get("/api/work/jobs").json() == []
    path = "/api/work/jobs"
    assert client.get(path + "?channel=unknown").status_code == 422
    assert client.post(path, json={}, headers={"Origin": "https://outside.test"}).status_code == 403
    assert client.post(path, json={"channel": "unknown"}).status_code == 422
    assert client.get(path + "/unknown").status_code == 404
    r = client.post(path, json={"channel": "sales", "brief": "Find customers", "topic": "ai"})
    assert r.status_code == 202
    assert client.get(path + "/" + r.json()["id"]).json()["channel"] == "sales"


def test_approved_reuse_filters_before_history_limit(client, tmp_path):
    from workroom.journal import Journal
    journal = Journal(tmp_path)
    with journal.db() as db:
        db.executemany("""INSERT INTO jobs (id,channel,brief,status,created,inputs)
                       VALUES (?, 'support', 'Case update', ?, ?, '{}')""",
                       [(str(i), 'cancelled' if i else 'approved', f'{i:03d}') for i in range(201)])
    path = "/api/work/jobs?channel=support"
    recent = client.get(path).raise_for_status().json()
    assert len(recent) == 200 and all(r["status"] == "cancelled" for r in recent)
    assert [r["id"] for r in client.get(path + "&approved_only=true").raise_for_status().json()] == ["0"]


def test_offline_planning_does_not_queue(client):
    assert client.post("/api/work/plan", json={"brief": "Summarize open tickets"}).status_code == 503
    assert not client.get("/api/work/jobs").json()


def test_memory_errors_do_not_reveal_settings(client):
    assert client.get("/api/work/memory/token").status_code == 422
    r = client.get("/api/work/memory/general")
    assert r.status_code == 503 and "connections.json" not in r.text


def test_validation_precedes_write(client):
    assert client.post("/api/work/memory/general", json={"title": "   ", "summary": "Hello"}).status_code == 422
    assert client.post("/api/work/jobs/a/decide", json={"reviewer": " ", "approve": True}).status_code == 422


def test_supplier_revoked_at_approval(client, tmp_path, monkeypatch):
    monkeypatch.setattr("workroom.routes.Settings.load", lambda: None)
    monkeypatch.setattr("workroom.knuten.memories", lambda *a: [])
    from workroom.journal import Journal
    db = Journal(tmp_path)
    quote = dict(vendor="Q", name="Quarry", amount=4000, lead_days=5)
    data = dict(channel="procurement", brief="Buy tools", required_days=10, budget=4300, quotes=[quote])
    key = db.create("procurement", "Buy tools", data)
    db.start(key)
    db.finish(key, "review", {"winner": quote})
    path = f"/api/work/jobs/{key}/decide"
    body = {"reviewer": "Jo", "approve": True}
    assert client.post(path, json=body).status_code == 409
    (tmp_path / "suppliers.csv").write_text("vendor,name,purchasing\nQ,Quarry,yes\n")
    assert client.post(path, json=body).json()["status"] == "approved"
    assert client.post(path, json=body).status_code == 409


def test_erp_does_not_accept_arbitrary_orders(client, tmp_path):
    from workroom.journal import Journal
    db = Journal(tmp_path)
    key = db.create("sales", "Sample", {})
    assert client.post(f"/api/work/jobs/{key}/rehearse", json={"winner": {}}).status_code == 409


def test_retry_links_to_immutable_history(client, tmp_path):
    from workroom.journal import Journal
    db = Journal(tmp_path)
    key = db.create("sales", "Research tools", dict(channel="sales", brief="Research tools", topic="tools"))
    path = f"/api/work/jobs/{key}/retry"
    assert client.post(path, json={}).status_code == 409
    db.cancel(key)
    new = client.post(path, json={}).json()["id"]
    assert db.read(new)["parent"] == key and db.read(key)["status"] == "cancelled"


def test_connection_status_without_credentials(client):
    data = client.get("/api/work/services").json()
    assert not data["model"] and not data["knuten"]
    assert set(data) == {"knuten", "model", "tryton", "suppliers"}


def test_desktop_serves_agent_workspace(client):
    html = client.get("/work")
    assert html.status_code == 200 and "work.js" in html.text
    assert client.get("/work.js").status_code == client.get("/work.css").status_code == 200
    assert "frame-ancestors 'none'" in html.headers["Content-Security-Policy"]


def test_invalid_repo_rejected_without_general_url_fetch(client):
    assert client.get("/api/work/research/repository", params={"slug": "https://localhost"}).status_code == 422


def test_portable_run_includes_history_without_settings(client, tmp_path):
    from workroom.journal import Journal
    db = Journal(tmp_path)
    key = db.create("general", "Example", {})
    db.start(key)
    db.record(key, "Scout", "Found it")
    result = client.get(f"/api/work/jobs/{key}/evidence")
    assert result.headers["content-disposition"].startswith("attachment")
    assert result.json()["steps"][0]["message"] == "Found it"
    assert "token" not in result.text


def test_purchase_export_rechecks_register(client, tmp_path, monkeypatch):
    from workroom.journal import Journal
    decisions = [dict(id="a", title="Buyer note", summary="Required text: PO-32")]
    monkeypatch.setattr("workroom.routes.Settings.load", lambda: None)
    monkeypatch.setattr("workroom.knuten.memories", lambda *_: decisions)
    db = Journal(tmp_path)
    quote = dict(vendor="A", name="Acme", amount=100, lead_days=1)
    data = dict(channel="procurement", brief="Test request", required_days=10, budget=200, quotes=[quote])
    key = db.create("procurement", data["brief"], data)
    db.start(key)
    db.record(key, "Knuten", "Loaded decisions", decisions)
    db.finish(key, "review", {"winner": quote, "notes": "Verify PO-32."})
    path = f"/api/work/jobs/{key}/purchase"
    assert client.get(path).status_code == 409
    db.decide(key, True, "Jo", "")
    suppliers = tmp_path / "suppliers.csv"
    suppliers.write_text("vendor,name,purchasing\nA,Acme,yes\n")
    draft = client.get(path).raise_for_status().json()
    assert draft["status"] == "draft" and draft["required_text"] == ["PO-32"]
    suppliers.write_text("vendor,name,purchasing\nA,Acme,no\n")
    assert client.get(path).status_code == 409


def test_revise_keeps_prior_handoff(client, tmp_path):
    from workroom.journal import Journal
    db = Journal(tmp_path)
    old = db.create("general", "Missing source", {})
    db.start(old)
    db.finish(old, "blocked", {"missing": ["Volume"]})
    r = client.post(f"/api/work/jobs/{old}/revise", json={"channel": "general", "brief": "Review volumes",
                    "context": "56 items", "assignments": [{"role": "Analyst", "task": "Count stock"}]})
    revised = db.read(r.json()["id"])
    assert revised["parent"] == old
    assert db.read(old)["outcome"] == {"missing": ["Volume"]}


def test_invalid_agent_fields_identified_without_input_echo(client):
    result = client.post("/api/work/jobs", json={"channel": "general", "brief": "sensitive content",
                         "assignments": [{"role": "analyst", "task": "x"}]})
    assert result.status_code == 422 and "task" in result.json()["error"]
    assert "sensitive content" not in result.text and "4 MB" not in result.text


def test_overloaded_queue_refuses_work_until_slot_released(client, tmp_path):
    from workroom.journal import Journal
    db = Journal(tmp_path)
    keys = [db.create("general", "Fill slot", {}) for _ in range(12)]
    data = {"channel": "sales", "brief": "Look for teams", "topic": "ai"}
    assert client.post("/api/work/jobs", json=data).status_code == 429
    assert len(db.jobs()) == 12
    db.cancel(keys[0])
    assert client.post("/api/work/jobs", json=data).status_code == 202


def test_discussion_requires_explicit_approved_run(client, tmp_path, monkeypatch):
    import httpx
    import json
    from types import SimpleNamespace
    from workroom.journal import Journal
    db = Journal(tmp_path)
    key = db.create("general", "Promise a refund", {"context": "private data", "memory_ids": ["a"]})
    memory = [dict(id="a", title="Support", summary="Required text: CASE-041\nForbidden text: kim@example.org\nDo not promise refunds.")]
    db.start(key)
    db.record(key, "Knuten", "Loaded", memory)
    db.finish(key, "review", {"summary": "Internal summary CASE-041"})
    path = f"/api/work/jobs/{key}/discuss"
    assert client.post(path, json={}).status_code == 409
    assert client.get(path).status_code == 409
    db.decide(key, True, "kim@example.org", "notes")
    sent = []
    target = dict(id="one", name="Support", workspace_id="main")
    def send(request):
        assert request.url.path == "/messages"
        data = json.loads(request.content)
        sent.append((data["channel_id"], data["content"]))
        return httpx.Response(200, json={"data": data | {"id": "id"}})

    monkeypatch.setattr("workroom.routes.Settings.load", lambda: SimpleNamespace(workspace="main"))
    monkeypatch.setattr("workroom.knuten.memories", lambda *_: memory)
    monkeypatch.setattr("workroom.knuten.private_channel", lambda *_: target)
    monkeypatch.setattr("workroom.knuten.channel_id", lambda *_: "replacement")
    monkeypatch.setattr("workroom.knuten.connect", lambda _: httpx.Client(
        base_url="http://localhost", transport=httpx.MockTransport(send)))
    preview = client.get(path).raise_for_status().json()
    assert preview["content"] == f"KaryaTrail · Approved review {key}\nCASE-041"
    assert preview["channel"] == "Support"
    body = dict(confirmation=preview["digest"])
    assert client.post(path, json={}).status_code == 409
    target["id"] = "two"
    assert client.post(path, json=body).status_code == 409
    assert not sent and "discussion" not in db.read(key)
    target["id"] = "one"
    assert client.post(path, json=body).status_code == 201
    assert sent == [("one", preview["content"])]
    assert client.post(path, json=body).status_code == 409
    assert len(sent) == 1 and db.read(key)["discussion"] == "id"


def test_crm_research_and_purchase_notes_cannot_leak_forbidden_text(client, tmp_path, monkeypatch):
    from workroom.journal import Journal
    decision = [dict(id="a", title="Private", summary="Forbidden text: confidential")]
    monkeypatch.setattr("workroom.routes.Settings.load", lambda: None)
    monkeypatch.setattr("workroom.knuten.memories", lambda *_: decision)
    db = Journal(tmp_path)
    key = db.create("sales", "Outreach", {})
    db.start(key)
    db.record(key, "Knuten", "Loaded", decision)
    profile = dict(name="Buyer", handle="buyer", source="https://github.com/buyer")
    db.finish(key, "review", dict(drafts=[dict(profile=profile, research="CONFIDENTIAL", draft="Hello")]))
    db.decide(key, True, "Reviewer", "")
    assert client.get(f"/api/work/jobs/{key}/prospects").status_code == 409
    assert client.get(f"/api/work/jobs/{key}/emails").status_code == 200
    quote = dict(vendor="Q", name="Quarry", amount=4000, lead_days=5)
    body = dict(channel="procurement", brief="Buy tools", required_days=10, budget=4300, quotes=[quote])
    (tmp_path / "suppliers.csv").write_text("vendor,name,purchasing\nQ,Quarry,yes\n")
    key = db.create("procurement", body["brief"], body)
    db.start(key)
    db.record(key, "Knuten", "Loaded", decision)
    db.finish(key, "review", dict(winner=quote, notes="Check the quote."))
    payload = dict(reviewer="Buyer", approve=True, note="confidential")
    assert client.post(f"/api/work/jobs/{key}/decide", json=payload).status_code == 409
    db.decide(key, True, "Reviewer", "confidential")
    assert client.get(f"/api/work/jobs/{key}/purchase").status_code == 409
    assert client.get(f"/api/work/jobs/{key}/evidence").status_code == 200
