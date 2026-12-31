"""Single-item Gmail I/O using the signed-in app and the native receipt checks."""
import base64
import re
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser

from fastapi import HTTPException


def _message_id(result):
    key = result.get("id") if isinstance(result, dict) else None
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", key):
        raise ValueError("Invalid Gmail ID")
    return key


def deliver(client, action, checkpoint=None):
    tool = {"gmail_send": "gmail.send_email", "gmail_draft": "gmail.create_draft"}[action["kind"]]
    draft = action["kind"] == "gmail_draft"
    result = client.call(tool, from_address=action["account"], to=action["target"], subject=action["title"],
                         payload={"mime_type": "text/plain", "charset": "utf-8", "body": {"content": action["body"]}},
                         response_fields=["id", "message"] if draft else ["id"])
    key = _message_id(result)
    message_id = _message_id(result.get("message")) if draft else key
    ref = {"id": key, "message_id": message_id}
    if checkpoint:
        checkpoint(ref)
    return verify(client, action, ref)


def verify(client, action, ref):
    from .connectors import _verify_mail

    draft = action["kind"] == "gmail_draft"
    key = _message_id(ref)
    message_id = _message_id({"id": ref["message_id"]})
    if not draft and key != message_id:
        raise ValueError("Unexpected message ID")
    mail = EmailMessage(policy=policy.SMTP)
    mail["From"], mail["To"], mail["Subject"] = action["account"], action["target"], action["title"]
    saved = client.call("gmail.read_email", format="raw", message_id=message_id)
    labels = saved.get("label_ids")
    expected_label = "DRAFT" if draft else "SENT"
    if (_message_id(saved) != message_id or not isinstance(labels, list)
            or {"SENT", "DRAFT"}.intersection(labels) != {expected_label}):
        raise ValueError("Unexpected Gmail item")
    encoded = saved.get("raw")
    if not isinstance(encoded, str) or not encoded:
        raise ValueError("Missing Gmail readback")
    raw = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
    parsed = BytesParser(policy=policy.default).parsebytes(raw)
    # The app can preserve the last line verbatim or append a single MIME terminator.
    body = action["body"].replace("\r\n", "\n")
    if (not body.endswith("\n") and parsed.get_content_type() == "text/plain"
            and parsed.get_content(errors="strict").replace("\r\n", "\n") == body + "\n"):
        body += "\n"
    mail.set_payload(body, charset="utf-8")
    _verify_mail(parsed, mail)
    return {"id": key, "message_id": message_id, "url": "", "verified": True}


def source(client, item):
    from .sources import _gmail_excerpt, _gmail_payload

    for args in ({"format": "metadata", "metadata_headers": ["From"]}, {"format": "full"}):
        message = client.call("gmail.read_email", message_id=item.id, **args)
        if (message.get("size_estimate") or 0) > 2_097_152:
            raise HTTPException(413, "This item is too large. Paste a short excerpt instead.")
        payload = _gmail_payload(item, message)
    return _gmail_excerpt(item, payload)
