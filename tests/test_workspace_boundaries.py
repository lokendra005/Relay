"""End-to-end access checks with fresh workspaces and no external services."""
import json
import time
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from cutover.app import WEB, create_app
from workroom import knuten
from workroom.journal import Journal
from workroom.settings import Settings, home
from workspace_login import login

LOCAL = "http://localhost"
JOBS = "/api/work/jobs"
REVIEWS = "/api/reviews"
ACCOUNT = "/api/account"
ACTIONS = "/api/work/actions"
DECISION = {"approve": True, "reviewer": "Untrusted display name"}


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "legacy"))
    monkeypatch.setenv("RELAY_PUBLIC_HOST", "team.example.org")
    return create_app(tmp_path)


@pytest.fixture
def owner(app, tmp_path):
    with TestClient(app, base_url=LOCAL) as client:
        login(client, tmp_path)
        yield client


def review(client):
    def csv(name):
        return {"name": name, "text": (WEB / "examples" / name).read_text()}

    data = dict(company="Private account", source=csv("source.csv"),
                approved=csv("approved.csv"), target=csv("corrected.csv"))
    return REVIEWS + "/" + client.post(REVIEWS, json=data).raise_for_status().json()["id"]


def new_workspace(client):
    profile = client.post(ACCOUNT + "/workspaces", json={"name": "Operations"}).raise_for_status().json()
    client.headers["X-Workspace"] = profile["workspace"]
    return profile["workspace"]


def test_signed_out_and_public_host(app):
    client = TestClient(app, base_url=LOCAL)
    for path in (JOBS, REVIEWS, ACCOUNT + "/me", ACTIONS + "/services", "/api/work/services"):
        assert client.get(path).status_code == 401
    assert client.post(JOBS, json={}).status_code == 401
    assert client.delete(REVIEWS + "/any/1").status_code == 401
    assert client.get("/signin").status_code == 200
    assert client.get(REVIEWS + "/sample/1").status_code == 200
    assert client.get("/owner-setup.txt").status_code == 404
    assert client.get("/identity.db").status_code == 404
    assert client.get("http://invalid.example.org/signin").status_code == 400
    assert client.get("http://team.example.org/signin").status_code == 403
    secure = client.get("https://team.example.org/signin")
    assert secure.status_code == 200
    assert "no-store" in secure.headers["Cache-Control"]
    assert secure.headers["Referrer-Policy"] == "same-origin"
    assert "frame-ancestors 'none'" in secure.headers["Content-Security-Policy"]


def test_origin_content_type_and_missing_workspace(owner):
    path = ACCOUNT + "/workspaces"
    for headers in ({"Origin": "https://other.example.org"}, {"Origin": "null"},
                    {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}):
        assert owner.post(path, json={"name": "Unwanted"}, headers=headers).status_code == 403
    assert owner.post(path, data={"name": "Unwanted"}).status_code == 415
    assert owner.post(path, json={"name": "x" * 8200}).status_code == 413
    del owner.headers["X-Workspace"]
    assert owner.post(path, json={"name": "Unwanted"}).status_code == 409
    assert len(owner.get(ACCOUNT + "/me").json()["workspaces"]) == 1


def test_members_can_read_but_cannot_approve_or_deliver(app, owner, tmp_path):
    invoice = review(owner)
    job = Journal(tmp_path).create("general", "Internal brief", {})
    email = "teammate@example.org"
    invitation = owner.post(ACCOUNT + "/invite", json={"email": email}).raise_for_status().json()
    with TestClient(app, base_url=LOCAL) as member:
        body = dict(code=invitation["code"], name="Teammate", email=email, password="disposable passphrase")
        profile = member.post(ACCOUNT + "/join", json=body).raise_for_status().json()
        member.headers["X-Workspace"] = profile["workspace"]
        assert profile["role"] == "member"
        assert member.get(JOBS + "/" + job).status_code == 200
        assert member.get(JOBS + "/" + job + "/discuss").status_code == 403
        assert member.get(invoice + "/1").status_code == 200
        assert member.get(ACTIONS + "/services").status_code == 403
        assert member.get("/api/work/providers").json() == ["local"]
        assert member.delete(invoice + "/1").status_code == 403
        for path, payload in (
            (invoice + "/approve", {"revision": 1, "reviewer": "Owner"}),
            (JOBS + "/" + job + "/decide", DECISION),
            (JOBS + "/" + job + "/discuss", {}),
            (JOBS, dict(channel="general", brief="Research", remote_consent=True,
                        assignments=[dict(provider="codex", role="Writer", task="Summarize risks")])),
            ("/api/work/memory/general", dict(title="Override", summary="Change policy")),
            (ACTIONS + "/jobs/" + job, dict(kind="slack", target="C12345", body="Share")),
            (ACTIONS + "/unknown/execute", dict(approve=True, digest="a" * 64)),
            (ACCOUNT + "/invite", {"email": "another@example.org"}),
        ):
            assert member.post(path, json=payload).status_code == 403, path
        owner.post(ACCOUNT + "/revoke", json={"user_id": profile["user_id"]}).raise_for_status()
        assert member.get(invoice + "/1/packet").status_code == 401
        assert member.get(JOBS + "/" + job).status_code == 401
    assert owner.get(invoice + "/1").json()["reviewer"] is None


def test_stale_tabs_and_cross_workspace_resource_ids(owner, tmp_path):
    invoice = review(owner)
    job = Journal(tmp_path).create("general", "Classified brief", {})
    key = JOBS + "/" + job
    workspace = new_workspace(owner)
    stale = {"X-Workspace": "personal"}
    assert owner.get(key, headers=stale).status_code == 409
    assert owner.post(ACCOUNT + "/invite", json={"email": "wrong@example.org"}, headers=stale).status_code == 409
    assert owner.delete(invoice + "/1", headers=stale).status_code == 409
    assert owner.get(JOBS).json() == owner.get(REVIEWS).json() == []
    for path in (key, key + "/evidence", key + "/deliverable", ACTIONS + "/jobs/" + job,
                 invoice + "/1", invoice + "/1/packet"):
        assert owner.get(path).status_code == 404, path
    assert owner.post(key + "/cancel", json={}).status_code == 404
    assert owner.post(key + "/decide", json=DECISION).status_code == 404
    assert owner.delete(invoice + "/1").status_code == 404
    owner.post(ACCOUNT + "/switch", json={"workspace": "personal"}).raise_for_status()
    assert owner.headers["X-Workspace"] == workspace
    assert owner.get(JOBS).status_code == 409
    owner.headers.update(stale)
    assert owner.get(key).json()["status"] == "queued"
    assert owner.get(invoice + "/1").json()["company"] == "Private account"


def test_worker_uses_its_workspace_memory_and_supplier_authority(owner, tmp_path, monkeypatch):
    # Knuten returns records from both workspaces. Its client must still scope the
    # returned decisions to the exact workspace and channel before model handoff.
    names = ("workspace", "general", "sales", "procurement")
    personal = {name: str(uuid4()) for name in names}
    team = {name: str(uuid4()) for name in names}
    Settings(**personal, token="unused", model_key="unused").save()

    def decision(ids, title):
        return dict(id=str(uuid4()), title=title, summary="Approval policy", generated_by="human",
                    knowledge_type="decision", status="active",
                    workspace_id=ids["workspace"], source_channel_id=ids["procurement"])

    records = [decision(personal, "Private policy"), decision(team, "Operations policy")]

    def knuten_api(request):
        if request.url.path == "/workspaces":
            result = {"id": team["workspace"]}
        elif request.url.path == "/channels":
            data = json.loads(request.content)
            assert data["visibility"] == "private" and data["workspace_id"] == team["workspace"]
            result = {"id": team[data["name"]]}
        else:
            assert request.url.path == "/knowledge"
            return httpx.Response(200, json={"success": True, "data": records,
                                             "pagination": dict(page=1, limit=200, total=2, pages=1)})
        return httpx.Response(200, json={"data": result})

    def connection(settings):
        return httpx.Client(base_url="https://knuten.example.org/", transport=httpx.MockTransport(knuten_api))

    monkeypatch.setattr(knuten, "connect", connection)
    monkeypatch.setattr("workroom.policy._assess", lambda _, rule, text, channel: ("pass", text))
    monkeypatch.setattr("workroom.model.generate", lambda settings, prompt, data: data["policies"][0]["title"])
    memory = "/api/work/memory/procurement"
    assert [row["title"] for row in owner.get(memory).json()] == ["Private policy"]
    (home() / "suppliers.csv").write_text("vendor,name,purchasing\nV,Vendor,no\n")
    workspace = new_workspace(owner)
    assert [row["title"] for row in owner.get(memory).json()] == ["Operations policy"]
    directory = tmp_path / "spaces" / workspace
    (directory / "suppliers.csv").write_text("vendor,name,purchasing\nV,Vendor,yes\n")
    payload = dict(channel="procurement", brief="Order supplies", required_days=10, budget=1000,
                   quotes=[dict(vendor="V", name="Vendor", amount=500, lead_days=3)])
    key = JOBS + "/" + owner.post(JOBS, json=payload).raise_for_status().json()["id"]
    for _ in range(200):
        job = owner.get(key).raise_for_status().json()
        if job["status"] not in {"queued", "running"}:
            break
        time.sleep(.01)
    assert job["status"] == "review", job
    assert job["outcome"]["notes"].endswith("Operations policy")
    assert "Private policy" not in json.dumps(job)
    approval = owner.post(key + "/decide", json=DECISION).raise_for_status().json()
    assert approval["decision"]["reviewer"] == "reviewer@example.org"
    assert owner.get(key + "/purchase").status_code == 200
    (directory / "suppliers.csv").write_text("vendor,name,purchasing\nV,Vendor,no\n")
    assert owner.get(key + "/purchase").status_code == 409


def test_changed_knuten_decision_blocks_every_delivery(owner, tmp_path, monkeypatch):
    db = Journal(tmp_path)
    monkeypatch.setattr("workroom.policy._assess", lambda _, rule, text, channel: ("pass", text))
    memory = [{"id": "a", "title": "Policy", "summary": "Use 30 days."}]
    key = db.create("general", "Renewal", {"memory_ids":["a"]})
    assert db.start(key)
    db.record(key, "Knuten", "Loaded memory", memory)
    db.finish(key, "review", {"summary": "Offer 30 days"})
    monkeypatch.setattr(Settings, "load", lambda: None)
    monkeypatch.setattr(knuten, "memories", lambda *args: [])
    path = JOBS + "/" + key
    assert owner.post(path + "/decide", json=DECISION).status_code == 409
    monkeypatch.setattr(knuten, "memories", lambda *args: memory)
    assert owner.post(path + "/decide", json=DECISION).json()["status"] == "approved"
    assert owner.get(path + "/deliverable").text == "Offer 30 days"
    monkeypatch.setattr(knuten, "memories", lambda *args: [dict(memory[0], summary="Only 14 days.")])
    assert owner.get(path + "/deliverable").status_code == 409
    assert owner.get(path + "/evidence").json()["outcome"]["summary"] == "Offer 30 days"
    preview = dict(kind="github", target="a/b", title="Renewal", body="Offer 30 days")
    assert owner.post(ACTIONS + "/jobs/" + key, json=preview).status_code == 409
    assert owner.post(path + "/discuss", json={}).status_code == 409
    assert "discussion" not in db.read(key)


POLICY = dict(id="a", title="Warranty", summary="Use case reference K-218 in the reply.")


@pytest.mark.parametrize("selected,snapshot", [
    (["a"], None), (["a"], []), (["a"], POLICY), (["a"], [{}]), (["a"], [None]),
    (["a"], [{"id": []}]), (["a"], [POLICY, POLICY]), (["a", "b"], [POLICY]),
    (["b"], [POLICY]), ([], [POLICY]),
])
def test_incomplete_knuten_history_cannot_be_approved(owner, tmp_path, monkeypatch, selected, snapshot):
    monkeypatch.setattr(Settings, "load", lambda: None)
    monkeypatch.setattr(knuten, "memories", lambda *_: [POLICY])
    db = Journal(tmp_path)
    key = db.create("general", "Warranty response", {"memory_ids": selected})
    db.start(key)
    if snapshot is not None:
        db.record(key, "Knuten", "Loaded decisions", snapshot)
    db.finish(key, "review", {"summary": "Case K-218"})
    assert owner.post(f"{JOBS}/{key}/decide", json=DECISION).status_code == 409
    assert db.read(key)["status"] == "review"


def test_legacy_draft_missing_knuten_reference_is_not_released(owner, tmp_path, monkeypatch):
    monkeypatch.setattr(Settings, "load", lambda: None)
    monkeypatch.setattr(knuten, "memories", lambda *_: [POLICY])
    db = Journal(tmp_path)
    key = db.create("general", "Warranty response", {"memory_ids": ["a"]})
    db.start(key)
    db.record(key, "Knuten", "Loaded decisions", [POLICY])
    db.finish(key, "review", {"summary": "A technician will review case K-2180."})
    path = JOBS + "/" + key
    result = owner.post(path + "/decide", json=DECISION)
    assert result.status_code == 409 and "K-218" in result.json()["detail"]
    # Previously approved records have no stored requirements. Recompute from the snapshot.
    assert db.decide(key, True, "Prior reviewer", "")
    assert owner.get(path + "/deliverable").status_code == 409
    assert owner.get(path + "/evidence").status_code == 200
