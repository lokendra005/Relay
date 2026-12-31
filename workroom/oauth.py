"""Workspace-local OAuth grants. Keep refresh tokens out of the work history."""
import base64
import hashlib
import os
import secrets
import sqlite3
import stat
from contextlib import contextmanager
from time import time
from urllib.parse import urlencode, urlsplit

import httpx

from contracts import digest

GOOGLE = "https://oauth2.googleapis.com/token"
SLACK = "https://slack.com/api/oauth.v2.access"


class InvalidState(Exception):
    """Expired, already used, or started in another browser session."""


def configured(service, settings, callback):
    url = urlsplit(callback)
    return bool(service in ("slack", "gmail") and settings.get("client_id") and settings.get("client_secret")
                and settings.get("redirect_uri") == callback
                and (url.scheme == "https" or (service == "gmail" and url.scheme == "http"
                                               and url.hostname in ("localhost", "127.0.0.1"))))


@contextmanager
def _store(root):
    path = root / "oauth.db"
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError("Private grant store required.")
    finally:
        os.close(fd)
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    try:
        db.executescript("""
            PRAGMA secure_delete=ON;
            CREATE TABLE IF NOT EXISTS attempts (
                session TEXT PRIMARY KEY, state TEXT, service TEXT, client TEXT, callback TEXT,
                verifier TEXT, expires INTEGER);
            CREATE TABLE IF NOT EXISTS grants (
                service TEXT PRIMARY KEY, client TEXT, token TEXT, refresh TEXT, expires INTEGER);
        """)
        with db:
            yield db
    finally:
        db.close()


def start(root, service, settings, callback, session):
    if not configured(service, settings, callback):
        raise ValueError("Missing OAuth app or incorrect callback origin")
    state = service + "." + secrets.token_urlsafe(32)
    query = dict(client_id=settings["client_id"], redirect_uri=callback, state=state, response_type="code")
    verifier = ""
    if service == "gmail":
        url = "https://accounts.google.com/o/oauth2/v2/auth"
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        query.update(scope="https://www.googleapis.com/auth/gmail.compose https://www.googleapis.com/auth/gmail.readonly",
                     access_type="offline", prompt="consent", code_challenge=challenge, code_challenge_method="S256")
    else:
        url = "https://slack.com/oauth/v2/authorize"
        query["scope"] = "chat:write,channels:history" + (",groups:history" if settings.get("private_channels") else "")
    with _store(root) as db:
        db.execute("DELETE FROM attempts WHERE expires < ?", (time(),))
        db.execute("INSERT OR REPLACE INTO attempts VALUES(?,?,?,?,?,?,?)",
                   (session, digest(state), service, settings["client_id"], callback, verifier, int(time()) + 600))
    return url + "?" + urlencode(query)


def _exchange(client, service, settings, data):
    if service == "slack":
        answer = client.post(SLACK, auth=(settings["client_id"], settings["client_secret"]), data=data)
        tokens = answer.raise_for_status().json()
        if not tokens.get("ok") or (("expires_in" in tokens or "refresh_token" in data)
                                    and not tokens.get("refresh_token")):
            raise ValueError("Incomplete Slack grant")
    else:
        credentials = dict(client_id=settings["client_id"], client_secret=settings["client_secret"])
        answer = client.post(GOOGLE, data=data | credentials)
        tokens = answer.raise_for_status().json()
        if not tokens.get("refresh_token") and not data.get("refresh_token"):
            raise ValueError("Offline access required")
        if "scope" in tokens:
            scopes = {scope.rsplit("/", 1)[-1] for scope in tokens["scope"].split()}
            if "gmail.modify" not in scopes and not {"gmail.compose", "gmail.readonly"} <= scopes:
                raise PermissionError("Incomplete Gmail consent")
    return tokens


def _save(db, service, settings, tokens, previous=None):
    expires = int(time()) + int(tokens["expires_in"]) if "expires_in" in tokens else 0
    db.execute("INSERT OR REPLACE INTO grants VALUES(?,?,?,?,?)",
               (service, settings["client_id"], tokens["access_token"], tokens.get("refresh_token", previous), expires))


def complete(root, service, settings, callback, session, state, code, identify):
    if not configured(service, settings, callback):
        raise InvalidState()
    with _store(root) as db:
        # Serialize against disconnect. A failed token exchange consumes its nonce too.
        db.execute("BEGIN IMMEDIATE")
        attempt = db.execute("""SELECT verifier FROM attempts WHERE session=? AND state=? AND service=?
                              AND client=? AND callback=? AND expires>=?""",
                             (session, digest(state), service, settings["client_id"], callback, time())).fetchone()
        if not attempt:
            raise InvalidState()
        db.execute("DELETE FROM attempts WHERE session=?", (session,))
        try:
            data = dict(code=code, redirect_uri=callback, grant_type="authorization_code")
            if service == "gmail":
                data["code_verifier"] = attempt["verifier"]
            with httpx.Client(timeout=10, trust_env=False, follow_redirects=False) as client:
                tokens = _exchange(client, service, settings, data)
                client.headers["Authorization"] = "Bearer " + tokens["access_token"]
                account = identify(client, service, settings)
            _save(db, service, settings, tokens)
            return account
        finally:
            db.commit()


def token(root, service, settings, client):
    with _store(root) as db:
        # Slack rotates refresh tokens on every use. Only one worker may redeem one.
        db.execute("BEGIN IMMEDIATE")
        grant = db.execute("SELECT * FROM grants WHERE service=? AND client=?",
                           (service, settings["client_id"])).fetchone()
        if not grant:
            raise PermissionError("No grant for this app")
        if not grant["expires"] or grant["expires"] > time() + 60:
            return grant["token"]
        tokens = _exchange(client, service, settings,
                           {"grant_type": "refresh_token", "refresh_token": grant["refresh"]})
        _save(db, service, settings, tokens, grant["refresh"])
        return tokens["access_token"]


def installed(root, service):
    if not (root / "oauth.db").exists():
        return False
    with _store(root) as db:
        return bool(db.execute("SELECT 1 FROM grants WHERE service=?", (service,)).fetchone())


def disconnect(root, service):
    with _store(root) as db:
        db.execute("DELETE FROM attempts WHERE service=?", (service,))
        db.execute("DELETE FROM grants WHERE service=?", (service,))
