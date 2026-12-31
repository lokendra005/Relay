"""Use an isolated Knuten account and its two private channels."""
from contextlib import contextmanager
import httpx

from .settings import Settings

API = "http://127.0.0.1:8080/api/v1/"


@contextmanager
def connect(settings: Settings):
    headers = {"Authorization": "Bearer " + settings.token.get_secret_value()}
    with httpx.Client(base_url=API, headers=headers, timeout=15, trust_env=False) as client:
        yield client


def memories(settings: Settings, channel: str):
    params = {"workspace_id": str(settings.workspace), "channel_id": channel_id(settings, channel),
              "status": "active", "knowledge_type": "decision", "limit": 10}
    with connect(settings) as client:
        records = client.get("knowledge", params=params).raise_for_status().json()["data"]
    return [{"id": item["id"], "title": item["title"], "summary": (item.get("summary") or "")[:500]}
            for item in records if item["workspace_id"] == str(settings.workspace)
            and item.get("source_channel_id") == params["channel_id"] and item.get("generated_by") == "human"]


def remember(settings: Settings, channel: str, title: str, summary: str):
    data = dict(workspace_id=str(settings.workspace), source_channel_id=channel_id(settings, channel),
                knowledge_type="decision", title=title, summary=summary)
    with connect(settings) as client:
        return client.post("knowledge", json=data).raise_for_status().json()["data"]["id"]


def post(settings: Settings, channel: str, content: str, parent: str = ""):
    """Keep a private Knuten discussion for the operator's run."""
    data = dict(workspace_id=str(settings.workspace), channel_id=channel_id(settings, channel),
                content=content, thread_id=parent)
    with connect(settings) as client:
        result = client.post("messages", json=data).raise_for_status().json()["data"]
    if result["channel_id"] != data["channel_id"] or result["content"] != content:
        raise ValueError("Knuten returned a different message.")
    return result["id"]


def channel_id(settings: Settings, channel: str):
    if channel not in ("general", "sales", "procurement") or not getattr(settings, channel):
        raise ValueError("This Knuten channel is not configured.")
    return str(getattr(settings, channel))
