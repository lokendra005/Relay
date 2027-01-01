"""An approved run is a prerequisite, never approval to deliver its result."""
import json
import re
import sqlite3
from contextlib import contextmanager
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from contracts import canonical, digest
from . import connected_apps, connected_slack, connectors, oauth
from .identity import COOKIE
from .columns import release_issues
from .requirements import approval_issue, draft_target, length_issue, missing_text, reference_issue, source_issue
from . import policy, purchasing
from .settings import Settings
from .journal import Journal, action_history, action_record, now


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


def routes(root, principal, preflight=None):
    api = APIRouter(prefix="/api/work/actions")
    journal = Journal(root)

    def owner(actor=Depends(principal)):
        if actor.role != "owner":
            raise HTTPException(403, "Only the workspace owner may deliver actions.")
        return actor

    def approved(key, body=None, title="", *, readback=False):
        try:
            job = journal.read(key)
        except KeyError:
            raise HTTPException(404, "Unknown run.")
        if job["status"] != "approved":
            raise HTTPException(409, "Approve the run first.")
        if preflight and not readback:
            required = preflight(job) or []
            if body is not None:
                if job["channel"] == "procurement":
                    expected = purchasing.proposal(job, required)
                    if body != expected["body"] or (title and title != expected["title"]):
                        raise HTTPException(409, "Use the approved purchase summary. Recheck quotes to change terms.")
                issues = release_issues(job, body, title)
                if issues:
                    raise HTTPException(409, issues[0])
                missing = missing_text(body, required)
                if missing:
                    raise HTTPException(409, "Message body is missing required wording: " + ", ".join(missing))
                issue = approval_issue(job["channel"], job["inputs"].get("context", ""), title + "\n" + body)
                if issue:
                    raise HTTPException(409, issue)
                issue = length_issue(body, draft_target(job))
                if issue:
                    raise HTTPException(409, issue + " Revise the message.")
                decisions = next((s["detail"] for s in job["steps"] if s["actor"] == "Knuten"), [])
                inputs = job["inputs"]
                if inputs.get("source_only"):
                    if body != job["outcome"]["summary"] or (title and source_issue(inputs["context"], title)):
                        raise HTTPException(409, "Use the approved source text and an exact source line for the title.")
                elif job["channel"] == "engineering":
                    issue = reference_issue("engineering", title + "\n" + body, job["brief"],
                                            inputs.get("context", ""), decisions, required, inputs.get("assignments", []))
                    if issue:
                        raise HTTPException(409, issue)
                if decisions:
                    settings = Settings.load()
                    context = {}
                    if job["channel"] == "sales":
                        profiles = [d["profile"] for d in job["outcome"]["drafts"]
                                    if body.startswith(f"Hi {d['profile']['name']} team,\n\n")]
                        context = dict(profile=profiles[0] if len(profiles) == 1 else {}, brief=job["brief"])
                    # A subject can contradict the body, but cannot supply a missing obligation.
                    for text in ([title + "\n" + body, body] if title else [body]):
                        checks = policy.screen(settings, decisions, text, "Message", job["channel"], **context)
                        failures = policy.issues(checks)
                        if failures:
                            raise HTTPException(409, failures[0] + ". Revise the message.")
        return job

    def fingerprint(job, actor, payload):
        return digest([actor.workspace, actor.user_id, job["id"], job["decision"], job["outcome"], payload])

    @api.get("/services")
    def services(request: Request, actor=Depends(owner)):
        result = {}
        for service in connectors.LIMITS:
            try:
                with _connection(root, service) as (client, account):
                    result[service] = {"connected": True, "account": account}
                    if isinstance(client, connected_apps.Apps):
                        result[service].update(via="codex_apps", destinations=client.destinations,
                                               can_connect=False, can_disconnect=False)
                        continue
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
            return action_history(db, key, actor.workspace)

    @api.post("/jobs/{key}")
    def preview(key: str, request: Proposal, actor=Depends(owner)):
        job = approved(key, request.body, request.title)
        with _connection(root, request.kind, request.target) as (client, account):
            if request.kind == "slack" and isinstance(client, connected_apps.Apps):
                try:
                    connected_slack.validate_body(request.body)
                except ValueError:
                    raise HTTPException(422, "Use plain text without mentions, tags or links for Slack.") from None
            payload = request.model_dump() | {"account": account}
            if isinstance(client, connected_apps.Apps):
                payload["via"] = "codex_apps"
        signature = fingerprint(job, actor, payload)
        with journal.db() as db:
            db.execute("""INSERT INTO actions(id,job,workspace,creator,payload,digest,status,created)
                VALUES(?,?,?,?,?,?,'preview',?) ON CONFLICT(digest) DO NOTHING""",
                       (uuid4().hex, key, actor.workspace, actor.user_id, canonical(payload), signature, now()))
            return action_record(db.execute("SELECT * FROM actions WHERE digest=?", (signature,)).fetchone())

    def owned_action(action_id, actor):
        with journal.db() as db:
            row = db.execute("SELECT * FROM actions WHERE id=? AND workspace=? AND creator=?",
                             (action_id, actor.workspace, actor.user_id)).fetchone()
        if not row:
            raise HTTPException(404, "Unknown action.")
        return row, json.loads(row["payload"])

    @api.post("/{action_id}/recheck")
    def recheck(action_id: str, actor=Depends(owner)):
        row, payload = owned_action(action_id, actor)
        prior = action_record(row)
        if (prior["status"] != "uncertain" or (payload.get("via") != "codex_apps" and payload["kind"] != "github")
                or not prior["receipt"] or not row["approved_by"]):
            raise HTTPException(409, "No pending receipt to check.")
        with _connection(root, payload["kind"], payload["target"]) as (client, account):
            via = "codex_apps" if isinstance(client, connected_apps.Apps) else None
            if (account != payload["account"] or via != payload.get("via")
                    or fingerprint(approved(row["job"], readback=True), actor, payload) != row["digest"]):
                raise HTTPException(409, "The connection or reviewed work changed.")
            try:
                verify = connectors.app_adapter(client).verify if via else connectors.verify_github
                receipt = verify(client, payload, prior["receipt"])
            except Exception:
                raise HTTPException(409, "Receipt still unconfirmed. Nothing was resent.") from None
        with journal.db() as db:
            db.execute("""UPDATE actions SET status='verified', receipt=?, error=NULL
                WHERE id=? AND status=? AND digest=? AND receipt=?""",
                       (canonical(receipt), action_id, row["status"], row["digest"], row["receipt"]))
            return action_record(db.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone())

    @api.post("/{action_id}/execute")
    def execute(action_id: str, request: Approval, actor=Depends(owner)):
        row, payload = owned_action(action_id, actor)
        if not request.approve or row["status"] != "preview" or request.digest != row["digest"]:
            raise HTTPException(409, "Approve the exact pending preview once.")
        job = approved(row["job"], payload["body"], payload["title"])
        with _connection(root, payload["kind"], payload["target"]) as (client, account):
            via = "codex_apps" if isinstance(client, connected_apps.Apps) else None
            if (via != payload.get("via") or account != payload["account"]
                    or fingerprint(job, actor, payload) != request.digest):
                raise HTTPException(409, "The account or reviewed work changed. Preview again.")
            if preflight:
                # The model review and provider connection can take long enough for policy to change.
                preflight(job)
            # Commit the claim before any write to a provider. Even after a crash,
            # this exact action must never be automatically dispatched a second time.
            with journal.db() as db:
                changed = db.execute("""UPDATE actions SET status='executing',approved_by=?,approved_at=?
                    WHERE id=? AND digest=? AND status='preview' AND payload=?
                    AND EXISTS(SELECT 1 FROM jobs WHERE id=actions.job AND status='approved')""",
                                     (actor.email, now(), action_id, request.digest, row["payload"]))
                if changed.rowcount != 1:
                    raise HTTPException(409, "The action was already claimed or changed.")

            def checkpoint(ref):
                # The write succeeded. A timeout on the following read must never cause a resend.
                with journal.db() as db:
                    db.execute("UPDATE actions SET receipt=? WHERE id=? AND status='executing'",
                               (canonical(dict(ref, verified=False)), action_id))

            error, receipt = None, None
            try:
                receipt = canonical(connectors.deliver(client, payload, checkpoint))
                status = "verified"
            except connectors.Rejected:
                status, error = "failed", "The provider rejected the request. Check permissions and destination."
            except Exception:
                status, error = "uncertain", "Delivery unconfirmed. Check the destination before taking further action."
            with journal.db() as db:
                db.execute("""UPDATE actions SET status=?,receipt=COALESCE(?,receipt),error=?
                    WHERE id=? AND status='executing'""",
                           (status, receipt, error, action_id))
                return action_record(db.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone())

    return api
