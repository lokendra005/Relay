"""Only MockTransport sees provider traffic. Never use a local service account."""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from workroom import actions, connectors
from workroom.journal import Journal

API = "/api/work/actions"
ISSUE = dict(kind="github", target="team/repo", title="Follow up", body="Start with the PO.")
EMAIL = dict(kind="gmail_send", target="buyer@example.org", title="Résumé", body="A&B\nThanks, Namita.")
SLACK = dict(kind="slack", target="C12345", body="Hi <!channel> & <@U12345>.")


def client(root, actor, preflight=None):
    app = FastAPI()
    app.include_router(actions.routes(root, lambda: actor, preflight))
    return TestClient(app)


def config(root, content):
    path = root / "integrations.json"
    path.write_text(json.dumps(content))
    path.chmod(0o600)
    return path


def run(root, approve=True):
    db = Journal(root)
    key = db.create("general", "Handle an order", {})
    db.start(key)
    db.finish(key, "review", {"summary": "Check inventory."})
    if approve:
        db.decide(key, True, "Owner", "Looks good.")
    return API + "/jobs/" + key


@pytest.fixture
def actor():
    return SimpleNamespace(role="owner", workspace="one", user_id="123", email="owner@example.org")


@pytest.fixture
def web(tmp_path, actor):
    return client(tmp_path, actor)


@pytest.fixture(autouse=True)
def provider(tmp_path, monkeypatch):
    config(tmp_path, {"github": {"token": "secret", "repositories": ["team/repo"]},
                      "slack": {"token": "secret"}, "gmail": {"refresh_token": "secret",
                                                               "client_id": "id", "client_secret": "secret"}})
    state = SimpleNamespace(writes=[], login="me", failure=None, readback=True, barrier=None)

    def respond(request):
        path = request.url.path
        if path == "/token":
            assert request.url.host == "oauth2.googleapis.com" and "Authorization" not in request.headers
            assert b"grant_type=refresh_token" in request.content and b"refresh_token=secret" in request.content
            return httpx.Response(200, json={"access_token": "fresh"})
        token = "fresh" if request.url.host == "gmail.googleapis.com" else "secret"
        assert request.headers["Authorization"] == f"Bearer {token}"
        if path == "/user":
            if state.barrier:
                state.barrier.wait(timeout=3)
            return httpx.Response(200, json={"login": state.login, "id": 8})
        if path == "/api/auth.test":
            return httpx.Response(200, json={"ok": True, "team_id": "T1", "user_id": "U1"})
        if path.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": "sales@example.com"})
        if request.method == "POST":
            state.writes.append((path, json.loads(request.content)))
            if state.failure == "timeout":
                raise httpx.ReadTimeout("secret provider response")
            if state.failure:
                return httpx.Response(state.failure, text="secret provider response")
            if path == "/repos/team/repo/issues":
                return httpx.Response(201, json={"number": 7, "id": 42})
            if path == "/api/chat.postMessage":
                return httpx.Response(200, json={"channel": "C12345", "ts": "123.123", "ok": True})
            assert path.endswith(("/drafts", "/messages/send"))
            return httpx.Response(200, json={"id": "q-9"})
        _, posted = state.writes[-1]
        if path == "/repos/team/repo/issues/7":
            return httpx.Response(200, json=posted | {"number": 7, "id": 42 if state.readback else 40})
        if path == "/api/conversations.history":
            assert request.url.params["latest"] == "123.123" and request.url.params["channel"] == "C12345"
            return httpx.Response(200, json={"ok": True, "messages": [{"ts": "123.123", "text": posted["text"]}]})
        assert path.endswith(("/drafts/q-9", "/messages/q-9")) and request.url.params["format"] == "raw"
        return httpx.Response(200, json=posted | {"id": "q-9", "labelIds": ["SENT"]})

    original = httpx.Client
    monkeypatch.setattr(connectors.httpx, "Client", lambda **kwargs: original(
        transport=httpx.MockTransport(respond), **kwargs))
    return state


def execute(web, record, **overrides):
    return web.post(f'{API}/{record["id"]}/execute', json={"approve": True, "digest": record["digest"]} | overrides)


@pytest.mark.parametrize("action", [ISSUE, SLACK, EMAIL, EMAIL | {"kind": "gmail_draft"}])
def test_exact_preview_execution_history_and_replay(tmp_path, actor, web, provider, action):
    url = run(tmp_path)
    record = web.post(url, json=action).json()
    assert record["status"] == "preview" and record["approved_by"] is None
    assert execute(web, record, approve=False).status_code == 409
    assert execute(web, record, approve="true").status_code == 422
    assert execute(web, record, digest="a" * 64).status_code == 409
    assert execute(web, record, body="override").status_code == 422
    assert not provider.writes
    result = execute(web, record).json()
    assert result["status"] == "verified" and result["receipt"]["verified"]
    assert result["approved_by"] == actor.email and result["approved_at"]
    if action == SLACK:
        message = provider.writes[0][1]
        assert message["text"] == "Hi &lt;!channel&gt; &amp; &lt;@U12345&gt;."
        assert not message["unfurl_links"] and not message["mrkdwn"]
    elif action == ISSUE:
        assert result["receipt"]["url"] == "https://github.com/team/repo/issues/7"
    web = client(tmp_path, actor)
    assert web.get(url).json() == [result] and web.post(url, json=action).json() == result
    assert execute(web, record).status_code == 409 and len(provider.writes) == 1


def test_isolation_and_permissions(tmp_path, actor, web, provider):
    url = run(tmp_path)
    record = web.post(url, json=ISSUE).json()
    actor.role = "member"
    assert web.get(url).json() == [record]
    assert web.get(API + "/services").status_code == 403
    assert web.post(url, json=ISSUE).status_code == execute(web, record).status_code == 403
    actor.role, actor.user_id = "owner", "other"
    assert execute(web, record).status_code == 404
    actor.workspace = "two"
    other = tmp_path / "other"
    other.mkdir()
    second = client(other, actor)
    assert second.get(url).status_code == execute(second, record).status_code == 404
    assert not second.get(API + "/services").json()["github"]["connected"]
    assert not provider.writes


def test_preflight_and_provider_identity(tmp_path, actor, provider):
    stale = False

    def check(job):
        if stale:
            raise HTTPException(409, "Source changed")

    web = client(tmp_path, actor, check)
    assert web.post(run(tmp_path, False), json=ISSUE).status_code == 409
    url = run(tmp_path)
    record = web.post(url, json=ISSUE).json()
    provider.login = "rotated"
    assert execute(web, record).status_code == 409
    provider.login = "me"
    stale = True
    assert web.post(url, json=ISSUE).status_code == execute(web, record).status_code == 409
    stale = False
    with Journal(tmp_path).db() as db:
        db.execute("UPDATE jobs SET outcome='{}'")
    assert execute(web, record).status_code == 409 and not provider.writes


def test_credentials_and_destinations(tmp_path, web, provider, monkeypatch):
    url = run(tmp_path)
    services = web.get(API + "/services")
    assert all(s["connected"] for s in services.json().values()) and "secret" not in services.text
    assert web.post(url, json=ISSUE | {"target": "wrong/repo"}).status_code == 503
    path = tmp_path / "integrations.json"
    path.chmod(0o644)
    assert web.post(url, json=ISSUE).status_code == 503
    path.chmod(0o600)
    path.rename(tmp_path / "actual")
    path.symlink_to(tmp_path / "actual")
    assert web.post(url, json=ISSUE).status_code == 503
    path.unlink()
    monkeypatch.setenv("GH_TOKEN", "ambient")

    def auth(cmd, **kwargs):
        assert cmd[-2:] == ["--user", "me"] and "GH_TOKEN" not in kwargs["env"]
        return SimpleNamespace(stdout="secret\n")

    monkeypatch.setattr(connectors.subprocess, "run", auth)
    assert web.post(url, json=ISSUE).status_code == 503
    config(tmp_path, {"github": {"gh_user": "me"}})
    assert web.post(url, json=ISSUE).status_code == 200
    provider.login = "wrong"
    assert web.post(url, json=ISSUE).status_code == 503 and not provider.writes


def test_only_one_claim_even_when_both_requests_pass_preflight(tmp_path, web, provider):
    record = web.post(run(tmp_path), json=ISSUE).json()
    provider.barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: execute(web, record).status_code, range(2)))
    assert sorted(results) == [200, 409] and len(provider.writes) == 1


@pytest.mark.parametrize("failure,status", [("timeout", "uncertain"), (503, "uncertain"),
                                            (None, "uncertain"), (403, "failed")])
def test_unconfirmed_or_rejected_delivery_never_replays(tmp_path, web, provider, failure, status):
    url = run(tmp_path)
    record = web.post(url, json=ISSUE).json()
    provider.failure, provider.readback = failure, False
    result = execute(web, record)
    assert result.json()["status"] == status and not result.json()["receipt"] and "secret" not in result.text
    assert web.post(url, json=ISSUE).json()["status"] == status
    assert execute(web, record).status_code == 409 and len(provider.writes) == 1


@pytest.mark.parametrize("bad", [ISSUE | {"target": "repo/.."}, ISSUE | {"target": "url/repo?x"},
                                 SLACK | {"target": "@channel"}, EMAIL | {"title": "OK\r\nBcc: rogue@example.org"},
                                 EMAIL | {"target": "a@example.com,b@example.com"}, EMAIL | {"body": " "}])
def test_reject_ambiguous_transport_inputs(web, bad):
    assert web.post(API + "/jobs/unused", json=bad).status_code == 422
