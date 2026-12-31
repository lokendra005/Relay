"""Synthetic provider APIs only. No local accounts, channels or inboxes."""
import base64
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_actions import config
from workroom import connectors, sources

API = "/api/work/sources"
ISSUE = {"service": "github", "target": "team/repo", "id": "87"}
SLACK = {"service": "slack", "target": "C12345", "id": "1730011055.123456"}
MAIL = {"service": "gmail", "target": "buyer@example.org", "id": "19cd28ab01"}
SETTINGS = {"github": {"token": "fake", "repositories": [ISSUE["target"]]},
            "slack": {"token": "fake", "channels": [SLACK["target"]]},
            "gmail": {"access_token": "fake", "senders": [MAIL["target"]], "recipients": ["sales@example.org"]}}


def part(text, kind="text/plain", **extra):
    encoded = base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")
    return {"mimeType": kind, "body": {"data": encoded}, **extra}


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    config(tmp_path, SETTINGS)
    item = SimpleNamespace(role="owner", requests=[], error=False,
                           issue=dict(number=87, title="Broken checkout", body_text="Refund pending",
                                      url="https://api.github.com/repos/team/repo/issues/87"),
                           message=dict(type="message", ts=SLACK["id"], text="Please confirm.\r\n<@U123>"),
                           sender="Buyer <buyer@example.org>", full_sender=None, mail_id=MAIL["id"],
                           parts=[part("Private attachment", filename="secret.txt"),
                                  part("HTML copy", "text/html"), part("Résumé\r\nOrder 87")])
    app = FastAPI()
    app.include_router(sources.routes(tmp_path, lambda: item))
    item.web = TestClient(app)

    def respond(request):
        path = request.url.path
        item.requests.append((request.method, path))
        assert request.headers["Authorization"] == "Bearer fake"
        assert request.method == "GET" or (request.method, path) == ("POST", "/api/auth.test")
        if item.error:
            return httpx.Response(401, text="private response")
        if path == "/user":
            return httpx.Response(200, json={"login": "pilot", "id": 7})
        if path == "/api/auth.test":
            return httpx.Response(200, json={"ok": True, "team_id": "T1", "user_id": "U1"})
        if path.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": "sales@example.org"})
        if path == "/repos/team/repo/issues/87":
            assert request.headers["Accept"] == "application/vnd.github.text+json"
            return httpx.Response(200, json=item.issue)
        if path == "/api/conversations.history":
            assert dict(request.url.params) == {"latest": SLACK["id"], "inclusive": "true",
                                                "limit": "1", "channel": SLACK["target"]}
            return httpx.Response(200, json={"ok": True, "messages": [item.message]})
        assert path == "/gmail/v1/users/me/messages/" + MAIL["id"]
        meta = request.url.params["format"] == "metadata"
        if meta:
            assert request.url.params["metadataHeaders"] == "From"
        else:
            assert request.url.params["format"] == "full"
        headers = [{"name": "From", "value": item.sender if meta else item.full_sender or item.sender},
                   {"name": "Subject", "value": "Order confirmation"}]
        payload = dict(headers=headers, mimeType="multipart/mixed", parts=[] if meta else item.parts)
        return httpx.Response(200, json={"id": item.mail_id, "payload": payload})

    original = httpx.Client
    monkeypatch.setattr(connectors.httpx, "Client", lambda **opts: original(
        transport=httpx.MockTransport(respond), **opts))
    return item


@pytest.mark.parametrize("payload,title,body", [
    (ISSUE, "Broken checkout", "Refund pending"),
    (SLACK, "Slack message", "Please confirm.\n<@U123>"),
    (MAIL, "Order confirmation", "Résumé\nOrder 87"),
])
def test_one_verified_source_no_dispatch(inbox, payload, title, body, tmp_path):
    response = inbox.web.post(API, json=payload).raise_for_status().json()
    assert set(response) == {"source", "title", "body"}
    assert payload["target"] in response["source"] and payload["id"] in response["source"]
    assert response["title"] == title and response["body"] == body
    assert len(inbox.requests) == (3 if payload == MAIL else 2)
    assert not (tmp_path / "workroom.db").exists()


def test_owner_only_and_workspace_allowlists(inbox, tmp_path):
    inbox.role = "member"
    assert inbox.web.post(API, json=SLACK).status_code == 403
    inbox.role = "owner"
    for item, target in ((SLACK, "C54321"), (ISSUE, "other/repo"), (MAIL, "sales@example.org")):
        assert inbox.web.post(API, json=item | {"target": target}).is_error
    config(tmp_path, {"gmail": {"access_token": "fake", "recipients": [MAIL["target"]]}})
    assert inbox.web.post(API, json=MAIL).status_code == 403
    other = tmp_path / "other"
    other.mkdir()
    app = FastAPI()
    app.include_router(sources.routes(other, lambda: inbox))
    assert TestClient(app).post(API, json=ISSUE).is_error
    assert not inbox.requests


@pytest.mark.parametrize("item", [ISSUE | {"target": "team/.."}, ISSUE | {"id": "1/comments"},
                                  SLACK | {"id": "latest"}, SLACK | {"target": "#all"},
                                  MAIL | {"id": "a?format=raw"}, MAIL | {"id": ".."},
                                  MAIL | {"target": "buyer@example.org\nCc:b@example.org"},
                                  MAIL | {"url": "https://example.org"}])
def test_unsafe_or_ambiguous_reference_is_rejected_locally(inbox, item):
    assert inbox.web.post(API, json=item).status_code == 422 and not inbox.requests


def test_no_nearby_issue_pull_request_or_message_fallback(inbox):
    for changed in [{"number": 88}, {"url": "https://api.github.com/repos/another/repo/issues/87"},
                    {"pull_request": {}}]:
        original = inbox.issue
        inbox.issue = original | changed
        response = inbox.web.post(API, json=ISSUE)
        assert response.is_error and "Refund" not in response.text
        inbox.issue = original
    inbox.message["ts"] = "1730011055.123455"
    assert inbox.web.post(API, json=SLACK).is_error


@pytest.mark.parametrize("attribute,value,reads", [
    ("sender", "buyer@example.org <wrong@example.org>", 1),
    ("sender", "buyer@example.org, second@example.org", 1),
    ("mail_id", "neighbor", 1),
    ("full_sender", "other@example.org", 2),
])
def test_sender_and_id_match_before_content_is_returned(inbox, attribute, value, reads):
    setattr(inbox, attribute, value)
    response = inbox.web.post(API, json=MAIL)
    assert response.is_error and "Order" not in response.text
    assert len(inbox.requests) == reads + 1  # plus live account identity


def test_no_html_attachment_or_provider_error_leak(inbox):
    disposition = [{"name": "Content-Disposition", "value": "attachment"}]
    inbox.parts = [part("Private data", headers=disposition), part("HTML", "text/html")]
    response = inbox.web.post(API, json=MAIL)
    assert response.status_code == 422 and "Private data" not in response.text
    inbox.error = True
    response = inbox.web.post(API, json=SLACK)
    assert response.status_code == 503 and "private response" not in response.text and "fake" not in response.text


def test_bounded_plain_text_including_non_bmp_characters(inbox):
    inbox.issue.update(title="Headline\ncontinued", body_text="\x01\u202e" + "😀" * 5000)
    result = inbox.web.post(API, json=ISSUE).raise_for_status().json()
    assert result["body"].startswith("😀") and result["body"].endswith("[truncated]")
    assert result["title"] == "Headline continued"
    assert len("\n".join(result.values()).encode("utf-16-le")) <= 8000
    inbox.issue["body_text"] = "x" * 2_097_152
    assert inbox.web.post(API, json=ISSUE).status_code == 413
