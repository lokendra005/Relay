"""Per-workspace, fixed-destination API clients. No ambient service credentials."""
import base64
import html
import json
import os
import re
import stat
import subprocess
from contextlib import contextmanager
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser

import httpx

from . import connected_apps, connected_mail, connected_slack, oauth

GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
SLACK = "https://slack.com/api/"
GITHUB = "https://api.github.com"
LIMITS = {"github": "repositories", "gmail": "recipients", "slack": "channels"}


class Rejected(Exception):
    """The service explicitly declined a write."""


class SenderDenied(PermissionError):
    """Gmail source access is distinct from delivery permission."""


def settings_for(root, service, target=None):
    fd = os.open(root / "integrations.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_size > 65536):
            raise PermissionError("Private credentials required.")
        settings = json.load(source)[service]
    if not isinstance(settings, dict):
        raise ValueError("Invalid connector")
    limit = LIMITS[service]
    if target is not None and limit in settings:
        if not isinstance(settings[limit], list) or target not in settings[limit]:
            raise PermissionError("Destination unavailable.")
    return settings


def _token(root, client, service, settings):
    if service in ("gmail", "slack") and "redirect_uri" in settings:
        return oauth.token(root, service, settings, client)
    if service == "gmail":
        if "refresh_token" not in settings:
            return settings["access_token"]
        data = {key: settings[key] for key in ("client_id", "client_secret", "refresh_token")}
        return client.post("https://oauth2.googleapis.com/token",
                           data=dict(data, grant_type="refresh_token")).raise_for_status().json()["access_token"]
    if service == "github" and "gh_user" in settings:
        env = {k: v for k, v in os.environ.items() if k not in {"GITHUB_TOKEN", "GH_TOKEN", "GH_DEBUG"}}
        return subprocess.run(["gh", "auth", "token", "--no-refresh", "--hostname", "github.com", "--user", settings["gh_user"]],
                              check=True, text=True, capture_output=True, timeout=5, env=env).stdout.strip()
    return settings["token"]


@contextmanager
def connect(root, kind, target=None, *, sender=None):
    """Identify the actual principal each time, including after rotation."""
    service = kind.split("_")[0]
    settings = settings_for(root, service, target)
    if sender is not None:
        senders = settings.get("senders")
        if service != "gmail" or not isinstance(senders, list) or sender not in senders:
            raise SenderDenied()
    if "codex_apps" in settings:
        limit = LIMITS[service]
        allowed = {"codex_apps", "account", limit}
        if service == "gmail":
            allowed.add("senders")
        if (settings["codex_apps"] is not True or service not in connected_apps.TOOLS
                or set(settings) - allowed or not settings.get("account")
                or not isinstance(settings.get(limit), list)
                or not all(isinstance(item, str) for item in settings[limit])):
            raise PermissionError("Invalid signed-in app configuration")
        with connected_apps.session(service) as client:
            account = client.identity()
            if account != settings["account"]:
                raise PermissionError("Unexpected signed-in account")
            client.destinations = settings[limit]
            yield client, account
        return
    with httpx.Client(timeout=10, trust_env=False, follow_redirects=False) as client:
        token = _token(root, client, service, settings)
        if not token or not isinstance(token, str):
            raise ValueError("Missing token")
        client.headers["Authorization"] = "Bearer " + token
        yield client, identify(client, service, settings)


def identify(client, service, settings):
    if service == "github":
        user = client.get(GITHUB + "/user").raise_for_status().json()
        if "gh_user" in settings and settings["gh_user"].lower() != user["login"].lower():
            raise PermissionError("Unexpected GitHub login")
        account = f'{user["login"]} · {int(user["id"])}'
    elif service == "slack":
        user = client.post(SLACK + "auth.test").raise_for_status().json()
        if not user["ok"]:
            raise PermissionError("Slack rejected this token")
        account = f'{user["team_id"]} · {user["user_id"]}'
    else:
        account = client.get(GMAIL + "/profile").raise_for_status().json()["emailAddress"]
    if not account or not account.isprintable():
        raise ValueError("Invalid service identity")
    return account


def _write(client, url, payload):
    response = client.post(url, json=payload)
    if response.status_code in (400, 401, 403, 404, 422, 429):
        raise Rejected()
    return response.raise_for_status().json()


def _github(client, action, checkpoint):
    path = f'{GITHUB}/repos/{action["target"]}/issues'
    fields = {"title": action["title"], "body": action["body"]}
    issue = _write(client, path, fields)
    if any(type(issue[k]) is not int or issue[k] <= 0 for k in ("number", "id")):
        raise ValueError("Invalid GitHub issue reference")
    ref = {"id": str(issue["number"]), "issue_id": issue["id"]}
    if checkpoint:
        checkpoint(ref)
    return verify_github(client, action, ref)


def verify_github(client, action, ref):
    number = int(ref["id"])
    path = f'{GITHUB}/repos/{action["target"]}/issues/{number}'
    stored = client.get(path).raise_for_status().json()
    author = stored["user"]
    if (stored["id"] != ref["issue_id"] or stored["number"] != number or "pull_request" in stored
            or stored["url"].lower() != path.lower() or f'{author["login"]} · {author["id"]}' != action["account"]
            or stored["title"] != action["title"] or stored["body"] != action["body"]):
        raise ValueError("Issue mismatch")
    return dict(ref, url=f'https://github.com/{action["target"]}/issues/{number}', verified=True)


def _slack(client, action):
    channel = action["target"]
    text = html.escape(action["body"], quote=False)
    sent = _write(client, SLACK + "chat.postMessage", {
        "channel": channel, "text": text, "mrkdwn": False, "parse": "none",
        "unfurl_links": False, "unfurl_media": False,
    })
    if not sent["ok"]:
        if sent.get("error") in {"channel_not_found", "not_in_channel", "missing_scope",
                                 "invalid_auth", "is_archived", "no_permission", "restricted_action"}:
            raise Rejected()
        raise ValueError("Unconfirmed Slack response")
    ts = sent["ts"]
    if sent["channel"] != channel or not re.fullmatch(r"[0-9]+\.[0-9]+", ts):
        raise ValueError("Unexpected Slack identity")
    query = {"channel": channel, "latest": ts, "inclusive": "true", "limit": 1}
    history = client.get(SLACK + "conversations.history", params=query).raise_for_status().json()
    saved = history["messages"][0]
    if not history["ok"] or saved["ts"] != ts or saved["text"] not in (text, action["body"]):
        raise ValueError("Message mismatch")
    return {"id": ts, "url": "", "verified": True}


def _verify_mail(parsed, mail):
    # Gmail may add a display name to the sender. Only the single approved mailbox may match.
    for name in ("From", "To"):
        values = parsed.get_all(name, [])
        if (len(values) != 1 or values[0].defects or len(values[0].addresses) != 1
                or values[0].addresses[0].addr_spec != mail[name]):
            raise ValueError("Email address mismatch")
    if any(name in parsed for name in ("Cc", "Bcc", "Resent-To", "Resent-Cc", "Resent-Bcc")):
        raise ValueError("Unexpected email recipient")
    if parsed.get_all("Subject") != [mail["Subject"]] or parsed["Subject"].defects:
        raise ValueError("Email subject mismatch")
    mime_headers = ("Content-Type", "Content-Transfer-Encoding", "Content-Disposition")
    if (any(len(parsed.get_all(h, [])) > 1 for h in mime_headers)
            or parsed.get_content_type() != "text/plain" or parsed.is_attachment()):
        raise ValueError("Unexpected email format")
    body = parsed.get_content(errors="strict")
    if parsed.defects or body.replace("\r\n", "\n") != mail.get_content().replace("\r\n", "\n"):
        raise ValueError("Email content mismatch")


def _gmail(client, action):
    draft = action["kind"] == "gmail_draft"
    mail = EmailMessage(policy=policy.SMTP)
    mail["From"], mail["To"], mail["Subject"] = action["account"], action["target"], action["title"]
    mail.set_content(action["body"], cte="base64")
    raw = {"raw": base64.urlsafe_b64encode(mail.as_bytes()).decode("ascii")}
    result = _write(client, GMAIL + ("/drafts" if draft else "/messages/send"), {"message": raw} if draft else raw)
    key = result["id"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", key):
        raise ValueError("Invalid message ID")
    path = GMAIL + ("/drafts/" if draft else "/messages/") + key
    saved = client.get(path, params={"format": "raw"}).raise_for_status().json()
    if saved["id"] != key or (not draft and "SENT" not in saved["labelIds"]):
        raise ValueError("Unexpected Gmail item")
    data = saved["message"] if draft else saved
    encoded = data["raw"]
    saved_bytes = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
    _verify_mail(BytesParser(policy=policy.default).parsebytes(saved_bytes), mail)
    return {"id": key, "url": "", "verified": True}


def app_adapter(client):
    if not isinstance(client, connected_apps.Apps):
        raise ValueError("Expected a connected app")
    return {"gmail": connected_mail, "slack": connected_slack}[client.service]


def deliver(client, action, checkpoint=None):
    if isinstance(client, connected_apps.Apps):
        return app_adapter(client).deliver(client, action, checkpoint)
    if action["kind"] == "github":
        return _github(client, action, checkpoint)
    return {"gmail_send": _gmail, "gmail_draft": _gmail, "slack": _slack}[action["kind"]](client, action)
