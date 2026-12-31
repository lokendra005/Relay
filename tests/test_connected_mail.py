"""The signed-in Gmail transport is always replaced with a local mock here."""
import base64
from email.message import EmailMessage
from email import policy
from unittest.mock import Mock, call

from fastapi import HTTPException
import pytest

from workroom import connected_mail
from workroom.sources import Source


ACTION = dict(kind="gmail_send", account="team@example.org", target="buyer@example.org",
              title="Résumé", body="Order 42\nDelivery confirmed ✓")
ITEM = Source(service="gmail", target=ACTION["target"], id="msg42")


def saved(body=ACTION["body"], *, cc=None, **overrides):
    mail = EmailMessage(policy=policy.SMTP)
    mail["From"] = "Team <team@example.org>"
    mail["To"] = ACTION["target"]
    mail["Subject"] = ACTION["title"]
    if cc:
        mail["Cc"] = cc
    mail.set_payload(body, charset="utf-8")
    encoded = base64.urlsafe_b64encode(mail.as_bytes()).decode().rstrip("=")
    return dict(id="msg42", label_ids=["SENT"], raw=encoded) | overrides


@pytest.mark.parametrize("draft", [True, False])
@pytest.mark.parametrize("terminator", ["", "\r\n"])
def test_exact_plain_text_write_and_verify_message_id(draft, terminator):
    client = Mock()
    response = {"id": "draft-1", "message": {"id": ITEM.id}} if draft else {"id": ITEM.id}
    labels = ["DRAFT"] if draft else ["SENT", "INBOX"]
    client.call.side_effect = [response, saved(ACTION["body"].replace("\n", "\r\n") + terminator, label_ids=labels)]
    action = dict(ACTION, kind="gmail_draft" if draft else "gmail_send")
    receipt = connected_mail.deliver(client, action)
    assert receipt == {"id": response["id"], "message_id": ITEM.id, "verified": True, "url": ""}
    assert client.call.call_args_list == [
        call("gmail.create_draft" if draft else "gmail.send_email", from_address=ACTION["account"],
             to=ACTION["target"], subject=ACTION["title"],
             payload={"mime_type": "text/plain", "charset": "utf-8", "body": {"content": ACTION["body"]}},
             response_fields=["id", "message"] if draft else ["id"]),
        call("gmail.read_email", format="raw", message_id="msg42")]


@pytest.mark.parametrize("readback", [
    saved(id="other"), saved(label_ids=["DRAFT"]), saved(label_ids=["DRAFT", "SENT"]),
    saved(label_ids="SENT"), saved(cc="other@example.org"), saved(ACTION["body"] + "\n\n"),
    saved(ACTION["body"] + " "), saved("Different"), saved(raw="!invalid"), saved(raw=None),
])
def test_ambiguous_write_never_verifies_or_resends(readback):
    client = Mock()
    client.call.side_effect = [{"id": ITEM.id}, readback]
    with pytest.raises(ValueError):
        connected_mail.deliver(client, ACTION)
    assert client.call.call_count == 2


@pytest.mark.parametrize("message_data", [None, {}, {"id": "msg/42"}])
def test_draft_without_a_valid_message_id_is_not_retried(message_data):
    client = Mock()
    client.call.return_value = {"id": "draft-1", "message": message_data}
    with pytest.raises(ValueError):
        connected_mail.deliver(client, dict(ACTION, kind="gmail_draft"))
    assert client.call.call_count == 1


def test_unknown_action_does_not_send():
    client = Mock()
    with pytest.raises(KeyError):
        connected_mail.deliver(client, dict(ACTION, kind="other"))
    client.call.assert_not_called()


def message(sender="Buyer <buyer@example.org>", **kwargs):
    headers = [{"name": "From", "value": sender}, {"name": "Subject", "value": "Follow up"}]
    return {"id": ITEM.id, "payload": {"headers": headers, **kwargs}}


def test_only_one_inline_plain_text_part_after_checked_metadata():
    client = Mock()
    client.call.side_effect = [
        message(),
        message(mime_type="multipart/mixed", parts=[
            {"mime_type": "text/plain", "body": {"attachment_id": "att", "content": "Do not import"}},
            {"mime_type": "text/plain", "body": {"content": "Skip"}, "filename": "private.txt"},
            {"mime_type": "multipart/alternative", "headers": None, "parts": [
                {"mime_type": "text/html", "body": {"content": "<b>Skip</b>"}},
                {"mime_type": "text/plain", "body": {"content": "Review order 42."}},
            ]},
        ]),
    ]
    assert connected_mail.source(client, ITEM) == ("Gmail · buyer@example.org · msg42", "Follow up", "Review order 42.")
    assert client.call.call_args_list == [
        call("gmail.read_email", message_id=ITEM.id, format="metadata", metadata_headers=["From"]),
        call("gmail.read_email", message_id=ITEM.id, format="full")]


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("bad", [message(sender="other@example.org"), message() | {"id": "other"}])
def test_sender_and_id_checked_at_both_steps(index, bad):
    client = Mock()
    client.call.side_effect = [message()] * index + [bad]
    with pytest.raises(ValueError):
        connected_mail.source(client, ITEM)
    assert client.call.call_count == index + 1


def test_no_oversized_or_attachment_only_import():
    client = Mock()
    client.call.side_effect = [message() | {"size_estimate": 2_097_153}, message(),
                               message(mime_type="text/plain", body={"attachment_id": "att"})]
    with pytest.raises(HTTPException) as exc:
        connected_mail.source(client, ITEM)
    assert exc.value.status_code == 413 and client.call.call_count == 1
    with pytest.raises(HTTPException) as exc:
        connected_mail.source(client, ITEM)
    assert exc.value.status_code == 422 and client.call.call_count == 3
