"""Read back an independently serialized Gmail response instead of echoing the request."""
import base64
from email import policy
from email.message import EmailMessage

import httpx
import pytest

from workroom.connectors import deliver


ACTION = dict(account="support@example.org", target="orders+west@example.org", title="Résumé du dossier",
              body="Confirmed ✓\r\nNext step: confirm 27 items.\n\n")


def receipt(kind="gmail_send", *, transform=lambda raw: raw, mime_policy=policy.SMTP, cte="base64"):
    draft = kind == "gmail_draft"
    saved = EmailMessage(policy=mime_policy)
    saved["From"] = 'Support <support@example.org>'
    saved["To"] = '"Orders, West" <orders+west@example.org>'
    saved["Subject"] = ACTION["title"]
    saved.set_content(ACTION["body"], cte=cte)
    raw = base64.urlsafe_b64encode(transform(saved.as_bytes())).decode().rstrip("=")
    calls = []

    def respond(request):
        calls.append(request.method)
        if request.method == "POST":
            assert request.url.path.endswith("/drafts" if draft else "/messages/send")
            return httpx.Response(200, json={"id": "saved"})
        assert request.url.path.endswith("/drafts/saved" if draft else "/messages/saved")
        assert request.url.params["format"] == "raw"
        stored = {"message": {"raw": raw}} if draft else {"raw": raw, "labelIds": ["SENT"]}
        return httpx.Response(200, json=dict(stored, id="saved"))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        try:
            return deliver(client, dict(ACTION, kind=kind))
        finally:
            assert calls == ["POST", "GET"]


@pytest.mark.parametrize("kind", ["gmail_draft", "gmail_send"])
@pytest.mark.parametrize("mime_policy,cte", [(policy.SMTP, "base64"), (policy.default, "quoted-printable")])
def test_same_mailboxes_with_display_names_and_equivalent_mime(kind, mime_policy, cte):
    assert receipt(kind, mime_policy=mime_policy, cte=cte) == {"id": "saved", "url": "", "verified": True}


@pytest.mark.parametrize("header", [
    b"From: support@example.org", b"To: orders+west@example.org", b"Cc: observer@example.org",
    b"Bcc: hidden@example.org", b"Resent-To: other@example.org", b"Subject: Different",
    b"Content-Type: text/plain", b"Content-Disposition: attachment", b"Content-Transfer-Encoding: binary",
])
def test_extra_headers_do_not_verify(header):
    with pytest.raises(ValueError):
        receipt(transform=lambda raw: header + b"\r\n" + raw)


@pytest.mark.parametrize("before,after", [
    (b"support@example.org", b"other@example.org"),
    (b"<orders+west@example.org>", b"<orders+west@example.org>, other@example.org"),
    (b"<orders+west@example.org>", b"<orders+west@example.org"),
    (b"text/plain", b"text/html"),
    (b"27 items", b"28 items"),
    (b"27 items", b"27  items"),
])
def test_header_or_decoded_content_mismatch(before, after):
    def change(raw):
        assert before in raw
        return raw.replace(before, after)
    with pytest.raises(ValueError):
        receipt(transform=change, cte="quoted-printable")
