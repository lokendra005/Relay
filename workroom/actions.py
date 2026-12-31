"""An approved run is a prerequisite, never approval to deliver its result."""
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from contracts import canonical, digest
from . import connectors, oauth
from .identity import COOKIE
from .journal import Journal, now


class OAuthCallback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: str = Field(pattern=r"^(slack|gmail)\.[a-zA-Z0-9_-]{43}$")
    code: str = Field(min_length=1, max_length=4096)


def _session(request, actor):
    cookie = request.cookies.get(COOKIE)
    if not cookie:
        raise HTTPException(401, "Sign in before connecting an account.")
    return digest([actor.workspace, actor.user_id, cookie])


def _callback(request):
    return str(request.url.replace(path="/work", query=""))


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["slack", "github", "gmail_draft", "gmail_send"]
    target: str = Field(min_length=1, max_length=254)
    title: str = Field(default="", max_length=200)
    body: str = Field(min_length=1, max_length=16000)

    @model_validator(mode="after")
    def validate_action(self):
        if not self.body.strip() or re.search(r"[\x00-\x08\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069]", self.body):
            raise ValueError("Enter a plain text message.")
        if self.kind == "slack":
            if self.title or len(self.body) > 4000 or not re.fullmatch(r"[CGD][A-Z0-9]{4,}", self.target):
                raise ValueError("Use a Slack channel ID, no title and up to 4,000 characters.")
            return self
        if not self.title.strip() or not self.title.isprintable():
            raise ValueError("Enter a single-line title or subject.")
        if self.kind == "github":
            if (not re.fullmatch(r"[a-zA-Z0-9-]{1,39}/[a-zA-Z0-9_.-]{1,100}", self.target)
                    or self.target.split("/")[1] in {".", ".."}):
                raise ValueError("Use owner/repository.")
        elif (not re.fullmatch(r"[a-zA-Z0-9_+-]+(?:\.[a-zA-Z0-9_+-]+)*@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+",
                               self.target) or len(self.target.split("@")[0]) > 64):
            raise ValueError("Use one recipient email address.")
        return self


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: bool = Field(strict=True)
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


@contextmanager
def _connection(root, kind, target=None):
    try:
        with connectors.connect(root, kind, target) as connection:
            yield connection
    except HTTPException:
        raise
    except Exception:
        # Never propagate a provider response, URL, credential or subprocess output.
        raise HTTPException(503, "Check the service account and allowed destinations.") from None


def _record(row):
    result = dict(row)
    result.update(json.loads(result.pop("payload")))
    if result["receipt"]:
        result["receipt"] = json.loads(result["receipt"])
    if (result["status"] == "executing" and datetime.now(timezone.utc)
            - datetime.fromisoformat(result["approved_at"]) > timedelta(minutes=5)):
        result.update(status="uncertain", error="Check the destination before taking further action.")
    return result


def routes(root, principal, preflight=None):
    api = APIRouter(prefix="/api/work/actions")
    journal = Journal(root)
    with journal.db() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS actions (
            id TEXT PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id),
            workspace TEXT NOT NULL, creator TEXT NOT NULL, payload TEXT NOT NULL,
            digest TEXT NOT NULL UNIQUE, status TEXT NOT NULL, created TEXT NOT NULL,
            approved_by TEXT, approved_at TEXT, receipt TEXT, error TEXT)""")
        db.execute("CREATE INDEX IF NOT EXISTS actions_by_job ON actions(job, workspace)")

    def owner(actor=Depends(principal)):
        if actor.role != "owner":
            raise HTTPException(403, "Only the workspace owner may deliver actions.")
        return actor

    def approved(key):
        try:
            job = journal.read(key)
        except KeyError:
            raise HTTPException(404, "Unknown run.")
        if job["status"] != "approved":
            raise HTTPException(409, "Approve the run first.")
        if preflight:
            preflight(job)
        return job

    def fingerprint(job, actor, payload):
        return digest([actor.workspace, actor.user_id, job["id"], job["decision"], job["outcome"], payload])

    @api.get("/services")
    def services(request: Request, actor=Depends(owner)):
        result = {}
        for service in connectors.LIMITS:
            try:
                with _connection(root, service) as (_, account):
                    result[service] = {"connected": True, "account": account}
            except HTTPException:
                result[service] = {"connected": False, "account": ""}
            result[service].update(can_connect=False, can_disconnect=False)
            if service in ("gmail", "slack"):
                try:
                    result[service]["can_disconnect"] = oauth.installed(root, service)
                    settings = connectors.settings_for(root, service)
                    result[service]["can_connect"] = oauth.configured(service, settings, _callback(request))
                except (KeyError, ValueError, TypeError, OSError, sqlite3.Error):
                    pass
        return result

    @api.post("/oauth/{service}/start")
    def start(service: Literal["gmail", "slack"], request: Request, actor=Depends(owner)):
        session = _session(request, actor)
        try:
            settings = connectors.settings_for(root, service)
            url = oauth.start(root, service, settings, _callback(request), session)
        except Exception:
            raise HTTPException(503, "Check the OAuth app credentials and redirect URI.") from None
        return {"url": url}

    @api.post("/oauth/complete")
    def complete(request: Request, body: OAuthCallback, actor=Depends(owner)):
        session = _session(request, actor)
        service = body.state.split(".")[0]
        try:
            settings = connectors.settings_for(root, service)
            account = oauth.complete(root, service, settings, _callback(request), session, body.state,
                                     body.code, connectors.identify)
        except oauth.InvalidState:
            raise HTTPException(409, "Connection expired or belongs to another session. Start again.") from None
        except Exception:
            raise HTTPException(503, "Could not connect the account. Check consent and try again.") from None
        return {"service": service, "account": account}

    @api.post("/oauth/{service}/disconnect")
    def disconnect(service: Literal["gmail", "slack"], actor=Depends(owner)):
        oauth.disconnect(root, service)
        return {"service": service, "disconnected": True}

    @api.get("/jobs/{key}")
    def history(key: str, actor=Depends(principal)):
        with journal.db() as db:
            if not db.execute("SELECT 1 FROM jobs WHERE id=?", (key,)).fetchone():
                raise HTTPException(404, "Unknown run.")
            return [_record(row) for row in db.execute(
                "SELECT * FROM actions WHERE job=? AND workspace=? ORDER BY created DESC", (key, actor.workspace))]

    @api.post("/jobs/{key}")
    def preview(key: str, request: Proposal, actor=Depends(owner)):
        job = approved(key)
        with _connection(root, request.kind, request.target) as (_, account):
            payload = request.model_dump() | {"account": account}
        signature = fingerprint(job, actor, payload)
        with journal.db() as db:
            db.execute("""INSERT INTO actions(id,job,workspace,creator,payload,digest,status,created)
                VALUES(?,?,?,?,?,?,'preview',?) ON CONFLICT(digest) DO NOTHING""",
                       (uuid4().hex, key, actor.workspace, actor.user_id, canonical(payload), signature, now()))
            return _record(db.execute("SELECT * FROM actions WHERE digest=?", (signature,)).fetchone())

    @api.post("/{action_id}/execute")
    def execute(action_id: str, request: Approval, actor=Depends(owner)):
        with journal.db() as db:
            row = db.execute("SELECT * FROM actions WHERE id=? AND workspace=? AND creator=?",
                             (action_id, actor.workspace, actor.user_id)).fetchone()
        if not row:
            raise HTTPException(404, "Unknown action.")
        payload = json.loads(row["payload"])
        if not request.approve or row["status"] != "preview" or request.digest != row["digest"]:
            raise HTTPException(409, "Approve the exact pending preview once.")
        with _connection(root, payload["kind"], payload["target"]) as (client, account):
            job = approved(row["job"])
            if account != payload["account"] or fingerprint(job, actor, payload) != request.digest:
                raise HTTPException(409, "The account or reviewed work changed. Preview again.")
            # Commit the claim before any write to a provider. Even after a crash,
            # this exact action must never be automatically dispatched a second time.
            with journal.db() as db:
                changed = db.execute("""UPDATE actions SET status='executing',approved_by=?,approved_at=?
                    WHERE id=? AND digest=? AND status='preview' AND payload=?
                    AND EXISTS(SELECT 1 FROM jobs WHERE id=actions.job AND status='approved')""",
                                     (actor.email, now(), action_id, request.digest, row["payload"]))
                if changed.rowcount != 1:
                    raise HTTPException(409, "The action was already claimed or changed.")
            error, receipt = None, None
            try:
                receipt = canonical(connectors.deliver(client, payload))
                status = "verified"
            except connectors.Rejected:
                status, error = "failed", "The provider rejected the request. Check permissions and destination."
            except Exception:
                status, error = "uncertain", "Delivery unconfirmed. Check the destination before taking further action."
            with journal.db() as db:
                db.execute("UPDATE actions SET status=?,receipt=?,error=? WHERE id=?",
                           (status, receipt, error, action_id))
                return _record(db.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone())

    return api
