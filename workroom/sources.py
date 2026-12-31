"""Fetch one identified item for owner review. No job, model call, or memory write."""
import base64
import json
import re
from email import policy
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import connected_apps, connected_mail, connected_slack, connectors


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")
    service: Literal["github", "slack", "gmail"]
    target: str = Field(min_length=1, max_length=254)
    id: str = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def exact_item(self):
        if self.service == "github":
            if (not re.fullmatch(r"[a-zA-Z0-9-]{1,39}/[a-zA-Z0-9_.-]{1,100}", self.target)
                    or self.target.split("/")[1] in {".", ".."} or not re.fullmatch(r"[1-9][0-9]{0,14}", self.id)):
                raise ValueError("Use owner/repository and a positive issue number.")
        elif self.service == "slack":
            if not re.fullmatch(r"[CGD][A-Z0-9]{4,}", self.target) or not re.fullmatch(r"[0-9]{1,16}\.[0-9]{1,6}", self.id):
                raise ValueError("Use a channel ID and exact message timestamp.")
        elif (not re.fullmatch(r"[a-zA-Z0-9_.+-]{1,64}@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+", self.target)
              or not re.fullmatch(r"[a-zA-Z0-9_-]+", self.id)):
            raise ValueError("Use the sender's email address and a Gmail message ID.")
        return self


def _get(client, url, **kwargs):
    # Bound decoded response size before parsing. Never fetch links or attachments.
    with client.stream("GET", url, **kwargs) as response:
        response.raise_for_status()
        raw = bytearray()
        for chunk in response.iter_bytes(chunk_size=65536):
            raw.extend(chunk)
            if len(raw) > 2_097_152:
                raise HTTPException(413, "This item is too large. Paste a short excerpt instead.")
    return json.loads(raw)


def _github(client, item):
    path = f"{connectors.GITHUB}/repos/{item.target}/issues/{item.id}"
    issue = _get(client, path, headers={"Accept": "application/vnd.github.text+json"})
    if issue["number"] != int(item.id) or issue["url"].lower() != path.lower() or "pull_request" in issue:
        raise ValueError("Unexpected issue")
    return f"GitHub · {item.target} · #{item.id}", issue["title"], issue.get("body_text") or ""


def _slack(client, item):
    query = {"channel": item.target, "latest": item.id, "inclusive": "true", "limit": 1}
    history = _get(client, connectors.SLACK + "conversations.history", params=query)
    message = history["messages"][0]
    if (not history["ok"] or message["ts"] != item.id or message.get("channel", item.target) != item.target
            or message["type"] != "message" or not message["text"].strip()):
        raise ValueError("Unexpected message")
    return f"Slack · {item.target} · {item.id}", "Slack message", message["text"]


def _header(part, name):
    values = [h["value"] for h in (part.get("headers") or []) if h["name"].lower() == name.lower()]
    if len(values) > 1:
        raise ValueError("Ambiguous header")
    return policy.default.header_factory(name, values[0] if values else "")


def _plain(part, depth=0):
    if depth > 6 or part.get("filename") or _header(part, "Content-Disposition").content_disposition == "attachment":
        return None
    kind = (part.get("mimeType") or part.get("mime_type") or "").lower()
    body = part.get("body") or {}
    if body.get("attachmentId") or body.get("attachment_id"):
        return None
    if kind == "text/plain" and isinstance(body.get("content"), str):
        return body["content"]  # The signed-in Gmail app already decoded text MIME parts.
    if kind == "text/plain" and body.get("data"):
        charset = _header(part, "Content-Type").params.get("charset", "utf-8").lower()
        if charset not in {"utf-8", "utf8", "us-ascii", "iso-8859-1", "windows-1252"}:
            raise ValueError("Unsupported encoding")
        return base64.b64decode(body["data"] + "=" * (-len(body["data"]) % 4),
                                altchars=b"-_", validate=True).decode(charset)
    if kind in {"multipart/alternative", "multipart/mixed", "multipart/related"}:
        for child in part.get("parts") or []:
            text = _plain(child, depth + 1)
            if text and text.strip():
                return text
    return None


def _gmail_payload(item, message):
    payload = message["payload"]
    sender = _header(payload, "From")
    if (message["id"] != item.id or sender.defects or len(sender.addresses) != 1
            or sender.addresses[0].addr_spec.lower() != item.target.lower()):
        raise ValueError("Unexpected email")
    return payload


def _gmail_excerpt(item, payload):
    body = _plain(payload)
    if not body or not body.strip():
        raise HTTPException(422, "No inline plain-text message. Paste a reviewed excerpt instead.")
    return f"Gmail · {item.target} · {item.id}", str(_header(payload, "Subject")) or "(no subject)", body


def _gmail(client, item):
    path = f"{connectors.GMAIL}/messages/{item.id}"
    # Match metadata before asking for content. Check both reads against the exact ID and sender.
    for query in ({"format": "metadata", "metadataHeaders": "From"}, {"format": "full", "fields": "id,payload"}):
        payload = _gmail_payload(item, _get(client, path, params=query))
    return _gmail_excerpt(item, payload)


def _clip(text, limit):
    clean = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "",
                   text.replace("\r\n", "\n").replace("\r", "\n")).strip()
    # Align with textarea maxlength, including non-BMP characters.
    raw = clean.encode("utf-16-le")
    if len(raw) <= limit * 2:
        return clean
    suffix = "… [truncated]"
    return raw[:2 * (limit - len(suffix))].decode("utf-16-le", "ignore") + suffix


def routes(root, principal):
    api = APIRouter(prefix="/api/work/sources")

    @api.post("")
    def read(item: Source, actor=Depends(principal)):
        if actor.role != "owner":
            raise HTTPException(403, "Only the workspace owner can import work.")
        mail = item.service == "gmail"
        try:
            with connectors.connect(root, item.service, None if mail else item.target,
                                    sender=item.target if mail else None) as (client, _):
                if isinstance(client, connected_apps.Apps):
                    fetch = {"slack": connected_slack.source, "gmail": connected_mail.source}[item.service]
                else:
                    fetch = {"github": _github, "slack": _slack, "gmail": _gmail}[item.service]
                source, title, body = fetch(client, item)
            title = _clip(" ".join(title.split()), 200)
            budget = 4000 - len(source) - len(title.encode("utf-16-le")) // 2 - 2
            return {"source": source, "title": title, "body": _clip(body, budget)}
        except connectors.SenderDenied:
            raise HTTPException(403, "Enable this address in the workspace Gmail senders list.") from None
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, "Could not verify that item. Check its ID, account and allowed sources.") from None

    return api
