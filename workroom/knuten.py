"""Use an isolated Knuten account and its private channels."""
import json
from contextlib import contextmanager

import httpx

from .channels import TEAM_CHANNELS
from .settings import Settings, team_channel_id

API = "http://127.0.0.1:8080/api/v1/"


@contextmanager
def connect(settings: Settings):
    headers = {"Authorization": "Bearer " + settings.token.get_secret_value()}
    with httpx.Client(base_url=API, headers=headers, timeout=15, trust_env=False) as client:
        yield client


def _decisions(client, params):
    # Knuten caps each page at 200 and counts machine-generated decisions too.
    limit = 200
    total = None
    seen = set()
    fields = ("id", "workspace_id", "source_channel_id", "generated_by", "status", "knowledge_type")
    incomplete = "Knuten returned an incomplete decision list. Refresh memory and try again."
    while total is None or len(seen) < total:
        page = len(seen) // limit + 1
        result = client.get("knowledge", params=dict(params, page=page, limit=limit)).raise_for_status().json()
        if not isinstance(result, dict) or result.get("success") is not True:
            raise ValueError(incomplete)
        rows, meta = result.get("data"), result.get("pagination")
        if not isinstance(rows, list) or not isinstance(meta, dict):
            raise ValueError(incomplete)
        if total is None:
            total = meta.get("total")
            if type(total) is not int or total < 0:
                raise ValueError(incomplete)
            if total > 1000:
                raise ValueError("Too many active Knuten decisions. Archive older decisions and retry.")
        if (meta.get("page") != page or meta.get("limit") != limit or meta.get("total") != total
                or meta.get("pages") != (total + limit - 1) // limit
                or len(rows) != min(limit, total - len(seen))):
            raise ValueError(incomplete)
        for item in rows:
            if (not isinstance(item, dict) or any(not isinstance(item.get(k), str) or not item[k].strip() for k in fields)
                    or item["id"] in seen):
                raise ValueError(incomplete)
            seen.add(item["id"])
            if (item["workspace_id"] != params["workspace_id"] or item["source_channel_id"] != params["channel_id"]
                    or item["generated_by"] != "human" or item["status"] != "active"
                    or item["knowledge_type"] != "decision"):
                continue
            if item.get("contested_at"):
                raise ValueError("Reconfirm contested decisions in Knuten before continuing.")
            summary = item.get("summary")
            if (not isinstance(item.get("title"), str) or not item["title"].strip()
                    or (summary is not None and not isinstance(summary, str))):
                raise ValueError(incomplete)
            yield {"id": item["id"], "title": item["title"], "summary": summary or ""}


def memories(settings: Settings, channel: str):
    params = {"workspace_id": str(settings.workspace), "channel_id": channel_id(settings, channel),
              "status": "active", "knowledge_type": "decision"}
    with connect(settings) as client:
        records = list(_decisions(client, params))
    # Team workflows send only selected records. Native workflows load the full channel.
    if channel not in TEAM_CHANNELS and (any(len(r["summary"]) > 6000 for r in records)
                                 or len(json.dumps(records, ensure_ascii=False)) > 10000):
        raise ValueError("Knuten decisions exceed the handoff limit. Shorten or archive decisions before retrying.")
    return records


def remember(settings: Settings, channel: str, title: str, summary: str):
    data = dict(workspace_id=str(settings.workspace), source_channel_id=channel_id(settings, channel),
                knowledge_type="decision", title=title, summary=summary)
    with connect(settings) as client:
        return client.post("knowledge", json=data).raise_for_status().json()["data"]["id"]


def private_channel(settings, channel):
    target = channel_id(settings, channel)
    with connect(settings) as client:
        row = client.get("channels/" + target).raise_for_status().json()["data"]
    if (not isinstance(row, dict) or row["id"] != target or row["workspace_id"] != str(settings.workspace)
            or row["visibility"] != "private" or not isinstance(row["name"], str)
            or not row["name"].strip() or not row["name"].isprintable()):
        raise ValueError("Could not verify the private channel.")
    return row


def post(settings: Settings, target_id: str, content: str, parent: str = ""):
    """Use the private channel ID bound to the confirmation, even if the slug changes."""
    data = dict(workspace_id=str(settings.workspace), channel_id=target_id,
                content=content, thread_id=parent)
    with connect(settings) as client:
        result = client.post("messages", json=data).raise_for_status().json()["data"]
    if result["channel_id"] != data["channel_id"] or result["content"] != content:
        raise ValueError("Knuten returned a different message.")
    return result["id"]


def channel_id(settings: Settings, channel: str):
    if channel in TEAM_CHANNELS and channel != "general":
        return team_channel_id(settings, channel)
    if channel not in ("general", "sales", "procurement") or not getattr(settings, channel):
        raise ValueError("This Knuten channel is not configured.")
    return str(getattr(settings, channel))
