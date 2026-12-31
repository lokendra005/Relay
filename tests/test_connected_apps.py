"""Exercise the connected desktop path without launching Codex or reading host credentials."""
import io
import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_actions import API, EMAIL, SLACK, config, run
from workroom import actions, connected_apps, connectors, sources

GMAIL = {"codex_apps": True, "account": "me@example.org", "recipients": [EMAIL["target"]],
         "senders": ["sender@example.org"]}
CHAT = {"codex_apps": True, "account": "T1 · U1", "channels": [SLACK["target"]]}


def rpc(service, *lines):
    process = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO("".join(json.dumps(line) + "\n" for line in lines)))
    return connected_apps.Apps(service, process)


def test_direct_app_only_no_model_turn_or_arbitrary_calls():
    results = [{}, {"thread": {"id": "thread"}}, {"structuredContent": {"email": GMAIL["account"]}}]
    client = rpc("gmail", *({"id": i, "result": result} for i, result in zip([1, 3, 4], results)))
    client.start("/sandbox")
    for tool in ("slack.slack_send_message", "gmail.search_email_ids", "gmail.trash_email"):
        with pytest.raises(PermissionError):
            client.call(tool)
    assert client.identity() == GMAIL["account"]
    sent = [json.loads(line) for line in client.process.stdin.getvalue().splitlines()]
    assert [m["method"] for m in sent] == ["initialize", "initialized", "thread/start", "mcpServer/tool/call"]
    assert sent[2]["params"]["ephemeral"] and sent[2]["params"]["sandbox"] == "read-only"
    assert sent[-1]["params"] == dict(threadId="thread", server="codex_apps", tool="gmail.get_profile", arguments={})


@pytest.mark.parametrize("message", [
    {"method": "requestApproval", "id": 3}, {"id": 1, "error": "private"},
    {"id": 1, "result": {"isError": True, "content": [{"text": "private"}]}}, {},
])
def test_no_interactive_approval_or_provider_details(message):
    client = rpc("gmail", message)
    client.thread = "thread"
    with pytest.raises((ValueError, PermissionError)) as error:
        client.identity()
    assert "private" not in str(error.value)
    assert len(client.process.stdin.getvalue().splitlines()) == 1


@pytest.mark.parametrize("workspaces,valid", [
    ({"teams": [{"id": "T1"}]}, True),
    ({"teams": [{"id": "T1"}, {"id": "T2"}]}, False),
    ({"teams": [{"id": "T1"}], "response_metadata": {"next_cursor": "more"}}, False),
])
def test_single_slack_identity(workspaces, valid):
    profile = {"text": json.dumps({"result": "User ID: U1\nUsername: test"})}
    client = rpc("slack", {"id": 1, "result": {"structuredContent": {"ok": True, **workspaces}}},
                 {"id": 2, "result": {"content": [profile]}})
    client.thread = "thread"
    if valid:
        assert client.identity() == CHAT["account"]
    else:
        with pytest.raises(ValueError):
            client.identity()


@pytest.mark.parametrize("settings", [
    dict(GMAIL, codex_apps=1), dict(GMAIL, token="secret"), dict(GMAIL, redirect_uri="http://test"),
    dict(GMAIL, recipients=None), dict(GMAIL, recipients="any"), dict(GMAIL, account=""),
    {k: v for k, v in GMAIL.items() if k != "recipients"},
])
def test_no_fallback_or_implicit_destinations(settings, tmp_path, monkeypatch):
    config(tmp_path, {"gmail": settings})
    monkeypatch.setattr(connected_apps, "session", lambda _: pytest.fail("No account lookup expected"))
    with pytest.raises(PermissionError), connectors.connect(tmp_path, "gmail"):
        pass


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    config(tmp_path, {"slack": CHAT, "gmail": GMAIL})
    owner = SimpleNamespace(user_id="123", workspace="one", role="owner", email="owner@example.org")
    service = FastAPI()
    service.include_router(actions.routes(tmp_path, lambda: owner))
    service.include_router(sources.routes(tmp_path, lambda: owner))
    state = SimpleNamespace(web=TestClient(service), account=GMAIL["account"], calls=Mock(), actor=owner)

    @contextmanager
    def session(kind):
        client = connected_apps.Apps(kind, None)
        client.identity = lambda: CHAT["account"] if kind == "slack" else state.account
        client.call = state.calls
        yield client

    monkeypatch.setattr(connected_apps, "session", session)
    return state


def test_owner_destinations_account_change_and_uncertain_write(desktop, tmp_path):
    web = desktop.web
    path = run(tmp_path)
    entries = web.get(API + "/services").json()
    assert entries["gmail"]["destinations"] == GMAIL["recipients"]
    assert "senders" not in entries["gmail"] and not entries["gmail"]["can_connect"]
    assert web.post(path, json=SLACK).status_code == 422
    assert web.post(path, json=dict(EMAIL, target="other@example.org")).status_code == 503
    record = web.post(path, json=EMAIL).json()
    assert record["via"] == "codex_apps"
    execute = f'{API}/{record["id"]}/execute'
    body = {"approve": True, "digest": record["digest"]}
    desktop.account = "changed@example.org"
    assert web.post(execute, json=body).status_code == 503
    desktop.calls.assert_not_called()
    desktop.account = GMAIL["account"]
    desktop.calls.side_effect = TimeoutError("private")
    response = web.post(execute, json=body)
    assert response.json()["status"] == "uncertain" and "private" not in response.text
    assert web.post(execute, json=body).status_code == 409
    assert desktop.calls.call_count == 1 and desktop.calls.call_args.args == ("gmail.send_email",)


def test_switching_transports_requires_another_preview(desktop, tmp_path, monkeypatch):
    record = desktop.web.post(run(tmp_path), json=EMAIL).json()
    config(tmp_path, {"gmail": {"access_token": "secret", "recipients": GMAIL["recipients"]}})
    monkeypatch.setattr(connectors, "identify", lambda *args: GMAIL["account"])
    monkeypatch.setattr(connectors, "deliver", lambda *args: pytest.fail("Unexpected delivery"))
    action = desktop.web.post(f'{API}/{record["id"]}/execute', json={"approve": True, "digest": record["digest"]})
    assert action.status_code == 409


def test_source_checks_role_sender_and_exact_mailbox(desktop):
    item = dict(service="gmail", target=GMAIL["senders"][0], id="msg1")
    path = "/api/work/sources"
    desktop.actor.role = "member"
    assert desktop.web.post(path, json=item).status_code == 403
    desktop.actor.role = "owner"
    assert desktop.web.post(path, json=dict(item, target=EMAIL["target"])).status_code == 403
    desktop.calls.assert_not_called()
    message = dict(id="msg1", payload=dict(headers=[{"name": "From", "value": item["target"]}],
                                           mime_type="text/plain", body={"content": "Order 123"}))
    desktop.calls.return_value = message
    assert desktop.web.post(path, json=item).json()["body"] == "Order 123"
    assert [c.kwargs["format"] for c in desktop.calls.call_args_list] == ["metadata", "full"]


def test_unresponsive_process_is_reaped_without_approval(monkeypatch):
    import sys
    from subprocess import Popen
    from threading import Timer

    children = []

    def stalled(command, **options):
        assert "app-server" in command and "exec" not in command
        child = Popen([sys.executable, "-I", "-c", "import time; time.sleep(10)"], **options)
        children.append(child)
        return child

    monkeypatch.setattr(connected_apps.subprocess, "Popen", stalled)
    monkeypatch.setattr(connected_apps, "Timer", lambda delay, stop: Timer(0.15, stop))
    with pytest.raises(ValueError, match="Missing"), connected_apps.session("gmail"):
        pytest.fail("Timed-out connection was accepted")
    assert len(children) == 1 and children[0].returncode is not None


@pytest.mark.parametrize("kind", ["slack", "gmail_send", "gmail_draft"])
def test_exact_approval_through_receipt_and_replay_protection(desktop, tmp_path, kind):
    from test_connected_mail import ACTION, saved
    from test_connected_slack import SENT, thread

    if kind == "slack":
        request = dict(SLACK, body="Order 42")
        desktop.calls.side_effect = [SENT, thread(user="U1", text=request["body"])]
    else:
        request = dict(EMAIL, kind=kind, title=ACTION["title"], body=ACTION["body"])
        desktop.account = ACTION["account"]
        config(tmp_path, {"gmail": dict(GMAIL, account=desktop.account)})
        draft = kind == "gmail_draft"
        desktop.calls.side_effect = [
            {"id": "d1", "message": {"id": "msg42"}} if draft else {"id": "msg42"},
            saved(label_ids=["DRAFT" if draft else "SENT"]),
        ]
    path = run(tmp_path)
    record = desktop.web.post(path, json=request).json()
    approve = {"approve": True, "digest": record["digest"]}
    url = f'{API}/{record["id"]}/execute'
    assert desktop.web.post(url, json=dict(approve, approve=False)).status_code == 409
    desktop.calls.assert_not_called()
    verified = desktop.web.post(url, json=approve).json()
    assert verified["status"] == "verified" and verified["receipt"]["verified"]
    assert desktop.web.post(url, json=approve).status_code == 409
    assert desktop.web.get(path).json() == [verified]
    assert desktop.calls.call_count == 2


@pytest.mark.parametrize("kind", ["slack", "gmail_draft", "gmail_send"])
def test_timeout_recheck_is_read_only_and_bound_to_owner(desktop, tmp_path, kind):
    from test_connected_mail import ACTION, saved
    from test_connected_slack import SENT, thread

    if kind == "slack":
        request = dict(SLACK, body="Order 42")
        provider_id = SENT
        confirmed = thread(user="U1", text=request["body"])
        read = "slack.slack_read_thread"
    else:
        request = dict(EMAIL, kind=kind, title=ACTION["title"], body=ACTION["body"])
        desktop.account = ACTION["account"]
        config(tmp_path, {"gmail": dict(GMAIL, account=desktop.account)})
        draft = kind == "gmail_draft"
        provider_id = {"id": "d1", "message": {"id": "msg42"}} if draft else {"id": "msg42"}
        confirmed = saved(label_ids=["DRAFT" if draft else "SENT"])
        read = "gmail.read_email"
    desktop.calls.side_effect = [provider_id, TimeoutError(), {}, confirmed]
    path = run(tmp_path)
    record = desktop.web.post(path, json=request).json()
    approval = {"approve": True, "digest": record["digest"]}
    url = f'{API}/{record["id"]}/'
    assert desktop.web.post(url + "recheck", json={}).status_code == 409
    uncertain = desktop.web.post(url + "execute", json=approval).json()
    assert uncertain["status"] == "uncertain" and uncertain["receipt"]["verified"] is False
    assert desktop.web.post(url + "execute", json=approval).status_code == 409
    desktop.actor.role = "member"
    assert desktop.web.post(url + "recheck", json={}).status_code == 403
    desktop.actor.role = "owner"
    desktop.actor.user_id = "other"
    assert desktop.web.post(url + "recheck", json={}).status_code == 404
    desktop.actor.user_id = "123"
    assert desktop.web.post(url + "recheck", json={}).status_code == 409
    assert desktop.web.get(path).json() == [uncertain]
    verified = desktop.web.post(url + "recheck", json={}).json()
    assert verified["status"] == "verified" and verified["receipt"]["verified"]
    assert not verified["error"] and verified["approved_at"] == uncertain["approved_at"]
    assert desktop.web.post(url + "recheck", json={}).status_code == 409
    assert desktop.web.get(path).json() == [verified]
    assert [c.args[0] for c in desktop.calls.call_args_list[1:]] == [read] * 3
    assert desktop.calls.call_args_list[1] == desktop.calls.call_args_list[-1]
