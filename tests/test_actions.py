"""Only MockTransport sees provider traffic. Never use a local service account."""
import json
import sqlite3
from urllib.parse import parse_qs, urlsplit
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from workroom import actions, connectors
from workroom.identity import COOKIE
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


def run(root, approve=True, *, policy=None):
    db = Journal(root)
    key = db.create("general", "Handle an order", {"memory_ids": ["a"]} if policy else {})
    db.start(key)
    if policy:
        db.record(key, "Knuten", "Loaded decisions", [{"id": "a", "title": "Orders", "summary": policy}])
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
    state = SimpleNamespace(writes=[], login="me", failure=None, readback={}, barrier=None, grants=[])

    def respond(request):
        path = request.url.path
        if path in ("/token", "/api/oauth.v2.access") and b"client_id=id" not in request.content:
            if path == "/api/oauth.v2.access":
                assert request.url.host == "slack.com" and request.headers["Authorization"].startswith("Basic ")
            else:
                assert request.url.host == "oauth2.googleapis.com" and "Authorization" not in request.headers
            data = parse_qs(request.content.decode())
            if data.get("grant_type") == ["authorization_code"]:
                assert data["redirect_uri"] == ["https://pilot.test/work"]
                if path == "/token":
                    assert "code_verifier" in data
            elif data["refresh_token"] != [f"refresh-{len(state.grants)}"]:
                return httpx.Response(400)
            state.grants.append(data)
            if state.failure:
                return httpx.Response(400, text="secret grant response")
            return httpx.Response(200, json={"ok": True, "access_token": "fresh" if path == "/token" else "secret",
                                             "refresh_token": f"refresh-{len(state.grants)}", "expires_in": 3600})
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
            if state.readback is None:
                raise httpx.ReadTimeout("secret provider response")
            issue = {"number": 7, "id": 42, "user": {"login": "me", "id": 8}, "url": str(request.url)}
            return httpx.Response(200, json=posted | issue | state.readback)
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


@pytest.mark.parametrize("action", [
    ISSUE | {"title": "Case K-218"}, EMAIL | {"title": "K-218"},
    EMAIL | {"kind": "gmail_draft", "title": "K-218"}, SLACK,
])
def test_body_must_keep_required_text_at_preview_and_execution(tmp_path, actor, web, provider, action):
    url = run(tmp_path)
    edited = action | {"body": "Review case K-218-A."}
    guarded = client(tmp_path, actor, lambda job: ["K-218"])
    refusal = guarded.post(url, json=edited)
    assert refusal.status_code == 409 and "K-218" in refusal.json()["detail"]
    assert guarded.get(url).json() == []

    # Reopen a preview created before body checks existed. Its fingerprint still matches.
    old = web.post(url, json=edited).raise_for_status().json()
    refusal = execute(guarded, old)
    assert refusal.status_code == 409 and "K-218" in refusal.json()["detail"]
    assert guarded.get(url).json() == [old] and not provider.writes
    valid = guarded.post(url, json=action | {"body": "Review case K-218."}).raise_for_status().json()
    assert execute(guarded, valid).json()["status"] == "verified"
    assert len(provider.writes) == 1


@pytest.mark.parametrize("action", [
    ISSUE | {"title": "Follow up on INT-44"},
    EMAIL | {"title": "Question about INT-44"},
    EMAIL | {"kind": "gmail_draft", "title": "Question about INT-44"},
    SLACK | {"body": "See int\u201144 for pricing."},
])
def test_forbidden_text_blocks_preview_and_legacy_execution(tmp_path, actor, web, provider, monkeypatch, action):
    monkeypatch.setattr("workroom.actions.Settings.load", lambda: None)
    monkeypatch.setattr("workroom.policy.review", lambda *_: pytest.fail("Literal rules need no model"))
    url = run(tmp_path, policy="Forbidden text: INT-44")
    guarded = client(tmp_path, actor, lambda job: [])
    denied = guarded.post(url, json=action)
    assert denied.status_code == 409 and "INT-44" in denied.json()["detail"]
    assert guarded.get(url).json() == []
    legacy = web.post(url, json=action).raise_for_status().json()
    denied = execute(guarded, legacy)
    assert denied.status_code == 409 and "INT-44" in denied.json()["detail"]
    assert guarded.get(url).json() == [legacy] and not provider.writes


def test_final_approval_rechecks_policy_on_the_entire_email(tmp_path, actor, provider, monkeypatch):
    rule = "Do not disclose the supplier."
    action = EMAIL | {"title": "Stock from Northwind"}
    calls = []

    def review(settings, rules, text, source, channel="general"):
        assert rules == [rule] and channel == "general"
        calls.append(text)
        status = "pass" if len(calls) <= 2 else "uncertain"
        return [dict(source=source, rule=rule, status=status, evidence="")]

    monkeypatch.setattr("workroom.actions.Settings.load", lambda: None)
    monkeypatch.setattr("workroom.policy.review", review)
    web = client(tmp_path, actor, lambda job: [])
    url = run(tmp_path, policy=rule)
    preview = web.post(url, json=action).raise_for_status().json()
    denied = execute(web, preview)
    assert denied.status_code == 409 and rule in denied.json()["detail"]
    message = action["title"] + "\n" + action["body"]
    assert calls == [message, action["body"], message]
    assert web.get(url).json() == [preview] and not provider.writes


def test_required_review_cannot_be_supplied_only_in_subject(tmp_path, actor, provider, monkeypatch):
    monkeypatch.setattr("workroom.actions.Settings.load", lambda: None)
    web = client(tmp_path, actor, lambda job: [])
    url = run(tmp_path, policy="Returns require a technician review.")
    action = EMAIL | dict(title="A technician review is required", body="Your case is open.")
    assert web.post(url, json=action).status_code == 409
    assert web.get(url).json() == [] and not provider.writes


def test_sales_preview_uses_only_the_greeted_prospect_and_original_introduction(tmp_path, actor, provider, monkeypatch):
    monkeypatch.setattr("workroom.actions.Settings.load", lambda: None)
    monkeypatch.setattr("workroom.policy.generate", lambda *_a, **_k: pytest.fail("No ungrounded classifier"))
    db = Journal(tmp_path)
    intro = "We help teams review work."
    key = db.create("sales", intro, {})
    db.start(key)
    db.record(key, "Knuten", "Loaded", [dict(id="a", summary="Use only verified public information.")])
    profiles = [dict(name=name, description=desc, source="https://github.com/" + name)
                for name, desc in [("Alpha", "Open source"), ("Beta", "20 reviewers")]]
    db.finish(key, "review", dict(drafts=[dict(profile=p, draft="Reviewed") for p in profiles]))
    db.decide(key, True, "Owner", "Checked")
    web = client(tmp_path, actor, lambda job: [])
    url = API + "/jobs/" + key
    body = f"Hi Beta team,\n\n{intro}\n\nHow do your 20 reviewers manage changes?"
    action = EMAIL | dict(kind="gmail_draft", title="A question about your team’s workflow", body=body)
    for edit in [dict(title="Since your acquisition"), dict(body=body.replace("Beta", "Alpha")),
                 dict(body=body.replace("Beta", "Unknown")), dict(body=body.replace("20", "100")),
                 dict(body=body.replace(intro, "We are your partners.")), dict(body=body.replace("20", "Acme"))]:
        assert web.post(url, json=action | edit).status_code == 409
    assert web.post(url, json=action).status_code == 200 and not provider.writes


def test_purchase_terms_cannot_change_after_review(tmp_path, actor, web, provider):
    from workroom.purchasing import proposal

    db = Journal(tmp_path)
    quote = dict(vendor="V01", name="Buyer Tools", amount=12345678, lead_days=1)
    key = db.create("procurement", "Private brief", dict(budget=12345679))
    db.start(key)
    db.finish(key, "review", dict(winner=quote))
    db.decide(key, True, "Owner", "Checked")
    url = API + "/jobs/" + key
    guarded = client(tmp_path, actor, lambda _: ["PO-45"])
    action = EMAIL | proposal(db.read(key), ["PO-45"])
    body = action["body"]
    assert "₹1,23,456.78" in body and "₹0.01 would remain" in body and "1 day." in body
    for update in [dict(title="Approved for purchase"), dict(body=body.replace("V01", "V03")),
                   dict(body=body.replace("456.78", "456.79")), dict(body=body.replace("1 day", "2 days")),
                   dict(body=body.replace("0.01", "1.01")), dict(body=body + "\nFunds reserved.")]:
        modified = action | update
        assert guarded.post(url, json=modified).status_code == 409
        legacy = web.post(url, json=modified).raise_for_status().json()
        assert execute(guarded, legacy).status_code == 409
    assert guarded.post(url, json=action).status_code == 200
    assert guarded.post(url, json=SLACK | {"body": body}).status_code == 200
    assert not provider.writes


def test_csv_edit_cannot_change_total_in_preview_or_legacy_dispatch(tmp_path, actor, web, provider):
    from workroom.columns import totals
    from workroom.routes import preflight

    db = Journal(tmp_path)
    source = "net\n32.75\n-2.50"
    key = db.create("general", "Add the invoices in INR", dict(context=source, total_column="net"))
    db.start(key)
    correct = "Total: INR 30.25"
    db.finish(key, "review", dict(summary=correct, agents=[dict(answer=correct)], calculation=totals(source, "net")))
    db.decide(key, True, "Owner", "Checked")
    url = API + "/jobs/" + key
    guarded = client(tmp_path, actor, preflight)
    for title, body in [(correct, "Check invoice 30.25"), ("Total: 80", correct), ("Report", "Total: INR −30.25")]:
        action = EMAIL | dict(title=title, body=body)
        assert guarded.post(url, json=action).status_code == 409
        legacy = web.post(url, json=action).raise_for_status().json()
        assert execute(guarded, legacy).status_code == 409
    assert guarded.post(url, json=EMAIL | dict(body=correct)).status_code == 200
    assert not provider.writes


def test_policy_change_during_connection_blocks_claim(tmp_path, actor, provider, monkeypatch):
    stale = False

    def check(job):
        if stale:
            raise HTTPException(409, "Source changed")

    web = client(tmp_path, actor, check)
    url = run(tmp_path)
    preview = web.post(url, json=ISSUE).raise_for_status().json()
    connect = connectors.connect

    def changed(*args, **kwargs):
        nonlocal stale
        stale = True
        return connect(*args, **kwargs)

    monkeypatch.setattr(connectors, "connect", changed)
    assert execute(web, preview).status_code == 409
    assert web.get(url).json() == [preview] and not provider.writes


def test_receipt_recovery_does_not_need_a_new_policy_review(tmp_path, actor, provider, monkeypatch):
    rule = "Do not disclose the supplier."
    monkeypatch.setattr("workroom.actions.Settings.load", lambda: None)
    monkeypatch.setattr("workroom.policy.review", lambda *_: [
        dict(source="Message", rule=rule, status="pass", evidence=ISSUE["body"])])
    web = client(tmp_path, actor, lambda job: [])
    preview = web.post(run(tmp_path, policy=rule), json=ISSUE).raise_for_status().json()
    provider.readback = None
    pending = execute(web, preview).raise_for_status().json()
    assert pending["status"] == "uncertain"

    def unavailable(*args):
        pytest.fail("A read-only receipt check must not require Knuten or a classifier")

    monkeypatch.setattr("workroom.policy.review", unavailable)
    provider.readback = {}
    recovered = client(tmp_path, actor, unavailable).post(f'{API}/{preview["id"]}/recheck', json={})
    result = recovered.raise_for_status().json()
    assert result["status"] == "verified" and result["approved_at"] == pending["approved_at"]
    assert result["receipt"]["verified"] and len(provider.writes) == 1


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


@pytest.mark.parametrize("failure,status", [("timeout", "uncertain"), (503, "uncertain"), (403, "failed")])
def test_unconfirmed_or_rejected_delivery_never_replays(tmp_path, web, provider, failure, status):
    url = run(tmp_path)
    record = web.post(url, json=ISSUE).json()
    provider.failure = failure
    result = execute(web, record)
    assert result.json()["status"] == status and not result.json()["receipt"] and "secret" not in result.text
    assert web.post(url, json=ISSUE).json()["status"] == status
    assert web.post(f'{API}/{record["id"]}/recheck', json={}).status_code == 409
    assert execute(web, record).status_code == 409 and len(provider.writes) == 1


def test_github_recheck_verifies_only_the_created_issue_without_a_second_write(tmp_path, actor, web, provider):
    url = run(tmp_path)
    record = web.post(url, json=ISSUE).json()
    recheck = f'{API}/{record["id"]}/recheck'
    provider.readback = None
    pending = execute(web, record).json()
    assert pending["status"] == "uncertain"
    assert pending["receipt"] == {"id": "7", "issue_id": 42, "verified": False}
    web = client(tmp_path, actor)
    assert web.post(url, json=ISSUE).json() == pending
    assert execute(web, record).status_code == 409
    actor.user_id = "other"
    assert web.post(recheck, json={}).status_code == 404
    actor.user_id = "123"
    provider.login, provider.readback = "rotated", {}
    assert web.post(recheck, json={}).status_code == 409
    provider.login = "me"
    for mismatch in ({"number": 8}, {"id": 40}, {"pull_request": {}}, {"user": {"login": "me", "id": 9}},
                     {"url": "https://api.github.com/repos/other/repo/issues/7"}, {"title": "New"}, {"body": "Other"}):
        provider.readback = mismatch
        assert web.post(recheck, json={}).status_code == 409
    assert web.get(url).json() == [pending]
    provider.readback = {}
    result = web.post(recheck, json={}).json()
    assert result["status"] == "verified" and result["approved_at"] == pending["approved_at"]
    assert result["receipt"] == {"id": "7", "issue_id": 42, "verified": True,
                                 "url": "https://github.com/team/repo/issues/7"}
    assert web.get(url).json() == [result]
    assert web.post(recheck, json={}).status_code == 409 and len(provider.writes) == 1


@pytest.mark.parametrize("bad", [ISSUE | {"target": "repo/.."}, ISSUE | {"target": "url/repo?x"},
                                 SLACK | {"target": "@channel"}, EMAIL | {"title": "OK\r\nBcc: rogue@example.org"},
                                 EMAIL | {"target": "a@example.com,b@example.com"}, EMAIL | {"body": " "}])
def test_reject_ambiguous_transport_inputs(web, bad):
    assert web.post(API + "/jobs/unused", json=bad).status_code == 422


@pytest.fixture
def pilot(tmp_path, actor):
    settings = {"client_id": "pilot", "client_secret": "hidden", "redirect_uri": "https://pilot.test/work"}
    config(tmp_path, {"gmail": settings, "slack": settings})
    web = client(tmp_path, actor)
    web.base_url = "https://pilot.test"
    web.cookies.set(COOKIE, "session")
    return web


def start_oauth(pilot, service):
    result = pilot.post(f"{API}/oauth/{service}/start", json={})
    assert result.status_code == 200 and "hidden" not in result.text
    url = urlsplit(result.json()["url"])
    assert url.scheme == "https" and url.hostname == ("slack.com" if service == "slack" else "accounts.google.com")
    params = parse_qs(url.query)
    assert params["redirect_uri"] == ["https://pilot.test/work"]
    if service == "gmail":
        assert params["access_type"] == ["offline"] and params["code_challenge_method"] == ["S256"]
    return dict(code="test-code", state=params["state"][0])


@pytest.mark.parametrize("service", ["gmail", "slack"])
def test_oauth_consent_refresh_and_disconnect(tmp_path, pilot, provider, service):
    status = pilot.get(API + "/services").json()[service]
    assert status["can_connect"] and not status["connected"] and not status["can_disconnect"]
    approval = start_oauth(pilot, service)
    answer = pilot.post(API + "/oauth/complete", json=approval)
    assert answer.status_code == 200 and answer.json()["service"] == service
    assert "secret" not in answer.text and "refresh" not in answer.text
    assert pilot.post(API + "/oauth/complete", json=approval).status_code == 409
    path = tmp_path / "oauth.db"
    assert path.stat().st_mode & 0o077 == 0
    for count in (2, 3):
        with sqlite3.connect(path) as db:
            db.execute("UPDATE grants SET expires=1")
        with ThreadPoolExecutor(max_workers=2) as pool:
            checks = list(pool.map(lambda _: pilot.get(API + "/services").json()[service], range(2)))
        assert all(item["connected"] and item["can_disconnect"] for item in checks)
        assert len(provider.grants) == count
    assert pilot.post(f"{API}/oauth/{service}/disconnect", json={}).status_code == 200
    status = pilot.get(API + "/services").json()[service]
    assert not status["connected"] and not status["can_disconnect"] and not provider.writes


def test_oauth_binds_user_session_workspace_and_nonce(tmp_path, pilot, actor, provider):
    callback = API + "/oauth/complete"
    approval = start_oauth(pilot, "gmail")
    assert pilot.post(callback, json=approval | {"state": "gmail." + "A"*43}).status_code == 409
    assert pilot.post(callback, json=approval | {"state": approval["state"].replace("gmail", "slack")}).status_code == 409
    pilot.cookies.set(COOKIE, "other-session")
    assert pilot.post(callback, json=approval).status_code == 409
    pilot.cookies.set(COOKIE, "session")
    actor.workspace = "changed"
    assert pilot.post(callback, json=approval).status_code == 409
    actor.workspace, actor.user_id = "one", "other-owner"
    assert pilot.post(callback, json=approval).status_code == 409
    actor.user_id, actor.role = "123", "member"
    assert pilot.post(callback, json=approval).status_code == 403
    assert pilot.post(API + "/oauth/slack/start", json={}).status_code == 403
    assert pilot.post(API + "/oauth/gmail/disconnect", json={}).status_code == 403
    actor.role = "owner"
    with sqlite3.connect(tmp_path / "oauth.db") as db:
        db.execute("UPDATE attempts SET expires=1")
    assert pilot.post(callback, json=approval).status_code == 409
    assert not provider.grants


def test_oauth_rejects_callback_mismatch_and_consumes_failed_exchange(pilot, provider):
    approval = start_oauth(pilot, "slack")
    response = pilot.post("https://other.test" + API + "/oauth/complete", json=approval)
    assert response.status_code == 409 and not provider.grants
    provider.failure = 401
    response = pilot.post(API + "/oauth/complete", json=approval)
    assert response.status_code == 503 and "secret" not in response.text
    assert pilot.post(API + "/oauth/complete", json=approval).status_code == 409
    assert len(provider.grants) == 1


def test_monitor_aggregates_one_query_and_evidence_matches_history(tmp_path, actor, web, monkeypatch):
    journal = Journal(tmp_path)
    url = run(tmp_path)
    key = url.rsplit("/", 1)[1]
    issue = web.post(url, json=ISSUE).json()
    execute(web, issue).raise_for_status()
    web.post(url, json=SLACK).raise_for_status()
    for title in ("Fresh", "Expired"):
        action = web.post(url, json=EMAIL | {"title": title}).json()
        with journal.db() as db:
            stamp = action["created"] if title == "Fresh" else "2000-01-01T00:00:00+00:00"
            db.execute("UPDATE actions SET status='executing',approved_at=? WHERE id=?", (stamp, action["id"]))
    for _ in range(10):
        run(tmp_path)
    statements = []
    original = sqlite3.connect

    def traced(*args, **kwargs):
        connection = original(*args, **kwargs)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(sqlite3, "connect", traced)
    jobs = journal.jobs(actor.workspace)
    assert len([sql for sql in statements if "SELECT" in sql.upper()]) == 1
    assert len(jobs) == 11 and jobs[-1]["id"] == key
    counts = {"verified": 1, "preview": 1, "executing": 1, "uncertain": 1}
    assert jobs[-1]["delivery"] == counts and jobs[-1]["status"] == "approved"
    assert "buyer@example.org" not in json.dumps(jobs)
    snapshot = journal.read(key, action_workspace=actor.workspace)
    assert snapshot["delivery"] == counts and snapshot["actions"] == web.get(url).json()
    assert not journal.read(key, action_workspace="other")["actions"]
    assert not journal.jobs("other")[-1]["delivery"]


def test_edited_body_respects_final_sentence_count(tmp_path, actor, provider):
    journal = Journal(tmp_path)
    key = journal.create("general", "Draft a two-sentence reply.", {"mode": "sequential"})
    journal.start(key)
    journal.finish(key, "review", {"summary": "The case is open. The technician will review it."})
    journal.decide(key, True, "Owner", "")
    web = client(tmp_path, actor, lambda job: [])
    url = API + "/jobs/" + key
    assert web.post(url, json=EMAIL | {"body": "Only one sentence."}).status_code == 409
    assert web.get(url).json() == [] and not provider.writes


def test_source_only_blocks_changes_before_delivery(tmp_path, actor, provider):
    from workroom.routes import preflight
    store = Journal(tmp_path)
    source = "Build status\n4 jobs failed."
    key = store.create("engineering", "Review the build", {"source_only":True,"context":source})
    store.start(key)
    store.finish(key,"review",{"summary":"4 jobs failed.","agents":[{"answer":"4 jobs failed."}]})
    store.decide(key,True,"Owner","Reviewed.")
    guarded = client(tmp_path, actor, preflight)
    payload = ISSUE | {"body":"4 jobs failed.","title":"Build status"}
    url = API + "/jobs/" + key
    assert guarded.post(url,json=payload|{"body":"4 jobs passed."}).status_code==409
    assert guarded.post(url,json=payload|{"title":"All clear"}).status_code==409
    assert guarded.post(url,json=payload).is_success
    assert not provider.writes


def test_all_source_lines_are_rechecked_before_delivery(tmp_path, actor, provider):
    from workroom.routes import preflight
    store = Journal(tmp_path)
    source = 'Build status\n4 jobs failed.\nThe cause is still unknown.'
    key = store.create('engineering', 'Review the build', {'source_only': True, 'source_all': True, 'context': source})
    store.start(key)
    shortened = 'Build status\n4 jobs failed.'
    store.finish(key, 'review', {'summary': shortened, 'agents': [{'answer': shortened}]})
    store.decide(key, True, 'Owner', 'Reviewed.')
    guarded = client(tmp_path, actor, preflight)
    response = guarded.post(API + '/jobs/' + key, json=ISSUE | {'title': 'Build status', 'body': shortened})
    assert response.status_code == 409
    assert not provider.writes
