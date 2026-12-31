from fastapi.testclient import TestClient

from cutover.app import create_app
from workroom.engine import Engine
from workroom.journal import Journal
from workspace_login import login


def test_only_owners_can_share_with_their_workspace_providers(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    owner = TestClient(app, base_url="http://localhost")
    member = TestClient(app, base_url="http://localhost")
    login(owner, tmp_path)
    profile = dict(email="teammate@example.org", name="Teammate", password="a disposable test passphrase")
    invite = owner.post("/api/account/invite", json={"email": profile["email"]}).json()
    joined = member.post("/api/account/join", json=dict(profile, code=invite["code"])).json()
    member.headers["X-Workspace"] = joined["workspace"]
    config = tmp_path / "providers.json"
    config.write_text('{"openai_key":"example"}')
    config.chmod(0o600)
    body = dict(channel="general", brief="Analyze the stock position", remote_consent=True,
                assignments=[dict(role="Analyst", task="Count stock", provider="openai")])
    db = Journal(tmp_path)
    key = db.create("general", body["brief"], body)
    db.cancel(key)
    monkeypatch.setattr(Engine, "submit", lambda self, request: "queued")
    jobs = "/api/work/jobs"

    assert member.get("/api/work/providers").json() == ["local"]
    assert member.post(jobs, json=body).status_code == 403
    assert member.post(f"{jobs}/{key}/revise", json=body).status_code == 403
    assert member.post(f"{jobs}/{key}/retry", json={}).status_code == 409
    assert owner.get("/api/work/providers").json() == ["local", "openai"]
    assert owner.post(jobs, json=dict(body, remote_consent=False)).status_code == 422
    assert owner.post(jobs, json=body).json() == {"id": "queued"}
    assert owner.post(f"{jobs}/{key}/retry", json={}).status_code == 409
    config.chmod(0o644)
    assert owner.post(jobs, json=body).status_code == 409
    assert owner.post(f"{jobs}/{key}/revise", json=body).status_code == 409
    config.chmod(0o600)
    switched = owner.post("/api/account/workspaces", json={"name": "Other team"}).json()
    owner.headers["X-Workspace"] = switched["workspace"]
    assert owner.get("/api/work/providers").json() == ["local"]
    assert owner.post(jobs, json=body).status_code == 409
