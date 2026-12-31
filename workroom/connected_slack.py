"""One approved Slack post or one exact parent message via the signed-in app."""
import html
import re


_LINK = re.compile(
    r"(?<![\w./?=&-])https://(?:[a-z0-9-]+\.)?slack\.com/archives/([CGD][A-Z0-9]+)/"
    r"p([0-9]{10})([0-9]{6})(?=$|[\s)>\]]|\.(?:\s|$))"
)


def validate_body(body):
    # This app accepts Markdown and has no parse=none switch. Never silently
    # rewrite the approved text or let a pasted reference notify other users.
    if (not body.strip() or len(body) > 4000
            or re.search(r"@|<[!#]|</?[a-z][^>\n]*>|://|\bwww\.|\]\s*[\[(]|^\s*\[.+?\]:",
                         html.unescape(body), re.IGNORECASE | re.MULTILINE)):
        raise ValueError("Use plain text without mentions, tags or links.")


def _read(client, channel, ts):
    result = client.call("slack.slack_read_thread", channel_id=channel, message_ts=ts,
                         limit=1, include_structured_content=True)
    data = result.get("slack_data")
    if (not isinstance(data, dict) or data.get("schema_version") != 1 or data.get("ok") is not True
            or data.get("channel_id") != channel or data.get("message_ts") != ts
            or not isinstance(data.get("messages"), list) or not data["messages"]):
        raise ValueError("Unexpected Slack thread")
    message = data["messages"][0]
    if (not isinstance(message, dict) or message.get("ts") != ts or message.get("thread_ts") not in (None, "", ts)
            or message.get("channel", channel) != channel or message.get("channel_id", channel) != channel
            or not isinstance(message.get("text"), str) or not message["text"].strip()):
        raise ValueError("Unexpected Slack message")
    return message


def source(client, item):
    message = _read(client, item.target, item.id)
    return f"Slack · {item.target} · {item.id}", "Slack message", message["text"]


def _timestamp(result, channel):
    # Only accept an exact Slack archive link or a structured channel and ts.
    # A transcript, display time, or bare timestamp in free text is insufficient.
    data = result.get("slack_data", result)
    if (not isinstance(data, dict) or data.get("ok", True) is not True or data.get("error")
            or data.get("channel", channel) != channel or data.get("channel_id", channel) != channel):
        raise ValueError("Unexpected Slack destination")
    ts = data.get("ts", data.get("message_ts"))
    if ts is not None:
        if (not isinstance(ts, str) or not re.fullmatch(r"[0-9]{1,16}\.[0-9]{1,6}", ts)
                or not ("channel" in data or "channel_id" in data) or data.get("message_ts", ts) != ts):
            raise ValueError("Unexpected Slack timestamp")
        return ts
    text = data.get("result") or data.get("permalink") or data.get("url")
    links = _LINK.findall(text) if isinstance(text, str) else []
    if len(links) != 1 or links[0][0] != channel:
        raise ValueError("Missing or ambiguous Slack link")
    _, seconds, fraction = links[0]
    return f"{seconds}.{fraction}"


def deliver(client, action, checkpoint=None):
    body, channel = action["body"], action["target"]
    validate_body(body)
    _, _, user = action["account"].partition(" · ")
    if action["kind"] != "slack" or not user or " · " in user:
        raise ValueError("Unexpected Slack action")
    result = client.call("slack.slack_send_message", channel_id=channel, message=body, unfurl_app_links=False)
    ts = _timestamp(result, channel)
    ref = {"id": ts}
    if checkpoint:
        checkpoint(ref)
    return verify(client, action, ref)


def verify(client, action, ref):
    user = action["account"].split(" · ")[1]
    ts = ref["id"]
    if not re.fullmatch(r"[0-9]{1,16}\.[0-9]{1,6}", ts):
        raise ValueError("Invalid Slack timestamp")
    saved = _read(client, action["target"], ts)
    if saved.get("user") != user or saved["text"] != action["body"]:
        raise ValueError("Slack message mismatch")
    return {"id": ts, "url": "", "verified": True}
