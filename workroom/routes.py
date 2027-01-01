"""Desktop API behind the same origin and host checks as Cutover."""
import subprocess
from contextvars import copy_context

import httpx
from fastapi import Query, APIRouter, Body, Depends, HTTPException, Request as HTTPRequest

from contracts import digest
from . import automatic, providers, erp, exports, knuten, memory_mcp, policy, purchasing, register
from .channels import Channel, TeamChannel, STARTERS, TEAM_CHANNELS
from .columns import release_issues
from .requests import General
from .engine import Engine, Request, inputs
from .github import repository
from .journal import Journal
from .model import ENDPOINT
from .requests import Decision, Memory, Purchase
from .settings import Settings
from .teams import Goal, plan
from .requirements import approval_issue, check_outputs, draft_target, forbidden_text, length_issue, reference_issue, required_text, source_issue, violations


def principal(request: HTTPRequest):
    return request.state.principal


def owner(request: HTTPRequest):
    actor = principal(request)
    if actor.role != "owner":
        raise HTTPException(403, "Only the workspace owner can do this.")
    return actor


def preflight(job, *, fields=()):
    if job["channel"] == "procurement":
        try:
            purchasing.verify(Purchase(**job["inputs"]), register.read(), job["outcome"]["winner"])
        except (ValueError, OSError):
            raise HTTPException(409, "Supplier check failed. Refresh the register and recheck quotes.")
    snapshot = next((s["detail"] for s in job["steps"] if s["actor"] == "Knuten"), [])
    if job["channel"] in TEAM_CHANNELS:
        issues = release_issues(job)
        if issues:
            raise HTTPException(409, issues[0])
        issue = length_issue(job["outcome"].get("summary", ""), draft_target(job))
        if issue:
            raise HTTPException(409, issue + " Revise the run.")
        ids = set(job["inputs"].get("memory_ids", []))
        if (not isinstance(snapshot, list) or len(snapshot) != len(ids)
                or any(not isinstance(item, dict) or not isinstance(item.get("id"), str) for item in snapshot)
                or {item["id"] for item in snapshot} != ids):
            raise HTTPException(409, "Missing decision history. Start a new run.")
    if job["channel"] in ("operations", "people"):
        for _, text in policy.drafts(job["channel"], job["outcome"]):
            issue = approval_issue(job["channel"], job["inputs"].get("context", ""), text)
            if issue:
                raise HTTPException(409, issue)
    settings = None
    if snapshot or job["channel"] not in TEAM_CHANNELS:
        try:
            settings = Settings.load()
            current = knuten.memories(settings, job["channel"])
        except (OSError, ValueError, KeyError, httpx.HTTPError):
            raise HTTPException(503, "Could not verify the decisions for this run.")
        matches = all(item in current for item in snapshot) if job["channel"] in TEAM_CHANNELS else snapshot == current
        if not matches:
            raise HTTPException(409, "Knuten decisions changed. Review memory and start a fresh run.")
    try:
        required = required_text(snapshot, job["inputs"].get("must_include", []))
        forbidden = forbidden_text(snapshot)
        if any(violations(field, forbidden) for field in fields):
            raise HTTPException(409, "An export field contains text prohibited by Knuten.")
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    inputs = job["inputs"]
    if inputs.get("source_only") or job["channel"] == "engineering":
        for text in [job["outcome"].get("summary", ""), *(a["answer"] for a in job["outcome"].get("agents", []))]:
            if inputs.get("source_only"):
                issue = source_issue(inputs["context"], text, inputs.get("source_all", False))
            else:
                issue = reference_issue("engineering", text, job["brief"], inputs.get("context", ""),
                                        snapshot, required, inputs.get("assignments", []))
            if issue:
                raise HTTPException(409, issue)
    issues = check_outputs(job["channel"], job["outcome"], required)
    if not issues:
        issues = policy.verify(settings, snapshot, job["channel"], job["outcome"], brief=job["brief"])
    if issues:
        raise HTTPException(409, issues[0] + ". Revise the run.")
    return required


def routes(root):
    api = APIRouter(prefix="/api/work")
    db = Journal(root)
    runner = Engine(db)
    db.recover()

    @api.get("/channels")
    def channels():
        return STARTERS

    @api.get("/providers")
    def enabled(actor=Depends(principal)):
        return providers.available(root) if actor.role == "owner" else ["local"]

    def check_team(body, actor):
        if isinstance(body, General) and body.remote:
            if actor.role != "owner":
                raise HTTPException(403, "Only owners can share handoffs with external providers.")
            configured = enabled(actor)
            if any(a.provider not in configured for a in body.assignments):
                raise HTTPException(409, "A selected provider is unavailable in this workspace.")

    @api.get("/jobs")
    def jobs(channel: Channel | None = None, approved_only: bool = False, actor=Depends(principal)):
        return db.jobs(actor.workspace, channel=channel, approved_only=approved_only)

    def read(key, action_workspace=None):
        try:
            return db.read(key, action_workspace=action_workspace)
        except KeyError:
            raise HTTPException(404, "Unknown run.")

    @api.get("/jobs/{key}")
    def detail(key: str):
        job = read(key)
        if job["channel"] == "procurement" and job["status"] == "approved":
            job["proposal"] = purchasing.proposal(job, job["outcome"].get("required_text", []))
        return job

    @api.post("/jobs", status_code=202)
    def start(request: Request, actor=Depends(principal)):
        check_team(request, actor)
        if isinstance(request, General) and not request.remote:
            try:
                request = automatic.enrich(request, preview(request.channel, request.brief))
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
        return {"id": runner.submit(request)}

    @api.post("/jobs/{key}/cancel")
    def cancel(key: str):
        detail(key)
        if not db.cancel(key):
            raise HTTPException(409, "This run is no longer active.")
        return detail(key)

    @api.post("/plan")
    def staff(goal: Goal):
        try:
            return plan(Settings.load(), goal)
        except (OSError, httpx.HTTPError, ValueError, KeyError):
            raise HTTPException(503, "Planner unavailable. Check the model or assign agents manually.")

    @api.get("/memory/{channel}")
    def memory(channel: Channel):
        try:
            return knuten.memories(Settings.load(), channel)
        except (OSError, httpx.HTTPError, ValueError, KeyError):
            raise HTTPException(503, "Could not read Knuten. Check your local connection.")

    @api.post("/memory/{channel}", status_code=201)
    def remember(channel: Channel, item: Memory, actor=Depends(owner)):
        try:
            required_text([item.model_dump()])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        try:
            return {"id": knuten.remember(Settings.load(), channel, item.title, item.summary)}
        except (OSError, httpx.HTTPError, ValueError, KeyError):
            raise HTTPException(503, "Could not confirm the entry. Refresh Knuten before retrying.")

    @api.get("/automatic/{channel}")
    def automatic_status(channel: TeamChannel):
        with db.db() as conn:
            status = {"enabled": automatic.enabled(conn, channel)}
            if automatic.local_notes(db):
                status["local_notes"] = True
            return status

    @api.post("/automatic/{channel}")
    def configure(channel: TeamChannel, enabled: bool = Body(embed=True, strict=True), actor=Depends(owner)):
        with db.db() as conn:
            if not enabled:
                conn.execute("UPDATE task_starts SET session=NULL WHERE channel=?", (channel,))
                conn.execute("DELETE FROM pending_turns WHERE channel=?", (channel,))
                conn.execute("DELETE FROM cursor_sessions WHERE channel=?", (channel,))
                conn.execute("DELETE FROM active_cases WHERE channel=?", (channel,))
            conn.execute("INSERT OR IGNORE INTO auto_memory VALUES(?)" if enabled
                         else "DELETE FROM auto_memory WHERE channel=?", (channel,))
        return {"enabled": enabled}

    @api.post("/automatic/{channel}/preview")
    def preview(channel: TeamChannel, brief: str = Body(embed=True, max_length=900)):
        try:
            return automatic.recall(db, channel, brief, team=True)
        except (OSError, ValueError, KeyError, httpx.HTTPError):
            raise HTTPException(409, "Could not verify automatic memory. Review the channel decisions.")

    @api.post("/automatic/{channel}/hide/{key}")
    def hide(channel: Channel, key: str, actor=Depends(owner)):
        with db.db() as conn:
            if not conn.execute("""UPDATE handoffs SET state='withdrawn' WHERE id=? AND channel=?
                                  AND state='checkpoint'""", (key, channel)).rowcount:
                raise HTTPException(409, "Note already unavailable.")
        return {"state": "withdrawn"}

    @api.get("/handoffs/{channel}/{key}")
    def full_note(channel: Channel, key: str, offset: int = 0):
        try:
            return automatic.read_note(db, channel, key, offset)
        except ValueError:
            raise HTTPException(404, "Note unavailable.") from None

    @api.get("/handoffs/{channel}")
    def handoffs(channel: Channel, before: int = Query(0, ge=0, le=2**63-1)):
        return memory_mcp.call(db, channel, "resume", {"before": before})

    @api.post("/handoffs/{channel}", status_code=201)
    def checkpoint(channel: Channel, item: Memory, actor=Depends(owner)):
        return memory_mcp.call(db, channel, "checkpoint", item.model_dump())

    @api.post("/handoffs/{channel}/{key}")
    def resolve(channel: Channel, key: str, approve: bool = Body(embed=True, strict=True), actor=Depends(owner)):
        # Commit the claim before calling Knuten. A lost response must never trigger a second write.
        with db.db() as conn:
            row = conn.execute("""UPDATE handoffs SET state=?, reviewer=?
                WHERE id=? AND channel=? AND state='pending' RETURNING title,summary""",
                ("publishing" if approve else "rejected", actor.user_id, key, channel)).fetchone()
        if not row:
            raise HTTPException(409, "Proposal unavailable or already reviewed.")
        if not approve:
            return {"state": "rejected"}
        decision_id = None
        try:
            decision_id = remember(channel, Memory(**dict(row)), actor)["id"]
            if not decision_id:
                raise HTTPException(503, "Verify the decision in Knuten.")
            return {"state": "approved", "id": decision_id}
        finally:
            with db.db() as conn:
                conn.execute("UPDATE handoffs SET state=?, decision_id=? WHERE id=?",
                             ("approved" if decision_id else "uncertain", decision_id, key))

    @api.post("/jobs/{key}/decide")
    def decide(key: str, body: Decision, actor=Depends(owner)):
        job = detail(key)
        if job["status"] != "review":
            raise HTTPException(409, "This run is not awaiting review.")
        if body.approve:
            preflight(job, fields=(job["brief"], body.note) if job["channel"] == "procurement" else ())
        if not db.decide(key, body.approve, actor.email, body.note):
            raise HTTPException(409, "The draft already has a decision.")
        return detail(key)

    @api.post("/jobs/{key}/rehearse")
    def rehearse(key: str):
        job = detail(key)
        if job["channel"] != "procurement" or job["status"] not in ("review", "approved"):
            raise HTTPException(409, "Select a valid purchase request.")
        try:
            winner = job["outcome"]["winner"]
            preflight(job, fields=(job["brief"], winner["name"]))
            return erp.preview(job["brief"], winner)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise HTTPException(409, "Could not verify the draft. Check Tryton and the current register.")

    @api.post("/jobs/{key}/retry", status_code=202)
    def retry(key: str):
        job = detail(key)
        if job["status"] in ("running", "queued"):
            raise HTTPException(409, "Wait for the active run to finish or stop it.")
        request = inputs.validate_python(job["inputs"])
        if isinstance(request, General) and request.remote:
            raise HTTPException(409, "Edit the handoff and confirm external sharing again.")
        return {"id": runner.submit(request, parent=key)}

    @api.get("/services")
    def services():
        health = dict(knuten=False, model=False, tryton=erp.runtime().is_file(), suppliers=0)
        try:
            health["suppliers"] = len(register.read())
        except (OSError, ValueError):
            pass
        try:
            settings = Settings.load()
        except (OSError, ValueError):
            return health
        try:
            with knuten.connect(settings) as client:
                result = client.get("channels", params={"workspace_id": str(settings.workspace)}, timeout=3)
                visible = {row["id"] for row in result.raise_for_status().json()["data"]}
                health["knuten"] = all(str(k) in visible for k in
                                       (settings.general, settings.sales, settings.procurement))
        except (httpx.HTTPError, KeyError, ValueError):
            pass
        try:
            headers = {"Authorization": "Bearer " + settings.model_key.get_secret_value()}
            models = httpx.get(ENDPOINT + "/models", headers=headers, timeout=3, trust_env=False)
            if any(row["id"] == settings.model for row in models.raise_for_status().json()["data"]):
                health["model"] = settings.model
        except (httpx.HTTPError, KeyError, ValueError):
            pass
        return health

    @api.get("/research/repository")
    def research(slug: str):
        try:
            return repository(slug.strip())
        except (ValueError, KeyError, httpx.HTTPError):
            raise HTTPException(422, "Check the public repository name or GitHub rate limit.")

    @api.get("/jobs/{key}/evidence")
    def evidence(key: str, actor=Depends(principal)):
        return exports.evidence(read(key, actor.workspace))

    @api.get("/jobs/{key}/prospects")
    def prospects(key: str):
        job = detail(key)
        if job["channel"] != "sales" or job["status"] != "approved":
            raise HTTPException(409, "Approve the campaign first.")
        fields = [field for d in job["outcome"]["drafts"]
                  for field in (d["research"], d["profile"]["name"], d["profile"]["handle"], d["profile"]["source"])]
        preflight(job, fields=fields)
        return exports.campaign(job)

    @api.get("/jobs/{key}/emails")
    def emails(key: str):
        job = detail(key)
        if job["channel"] != "sales" or job["status"] != "approved":
            raise HTTPException(409, "Approve the campaign first.")
        preflight(job)
        return exports.email_drafts(job)

    @api.get("/jobs/{key}/purchase")
    def purchase(key: str):
        job = detail(key)
        if job["channel"] != "procurement" or job["status"] != "approved":
            raise HTTPException(409, "Approve the request first.")
        winner = job["outcome"]["winner"]
        required = preflight(job, fields=(job["brief"], winner["name"], winner["vendor"], job["decision"]["note"]))
        return exports.purchase(job, required)

    @api.get("/jobs/{key}/deliverable")
    def deliverable(key: str):
        job = detail(key)
        if job["channel"] not in TEAM_CHANNELS or job["status"] != "approved":
            raise HTTPException(409, "Approve the team's work first.")
        preflight(job)
        return exports.deliverable(job)

    @api.post("/jobs/{key}/revise", status_code=202)
    def revise(key: str, body: General, actor=Depends(principal)):
        check_team(body, actor)
        detail(key)
        try:
            new_id = db.revise(key, body)
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        runner.pool.submit(copy_context().run, runner.execute, new_id)
        return {"id": new_id}

    def approval_receipt(key, actor):
        job = detail(key)
        if job["status"] != "approved":
            raise HTTPException(409, "Only approved reviews can be shared.")
        if job.get("discussion"):
            raise HTTPException(409, "Already submitted. Check the Knuten channel.")
        required = preflight(job)
        content = "\n".join([f"KaryaTrail · Approved review {key}", *required])
        snapshot = next((s["detail"] for s in job["steps"] if s["actor"] == "Knuten"), [])
        if violations(content, forbidden_text(snapshot)) or "@" in content:
            raise HTTPException(409, "The approval receipt contains prohibited text or a mention.")
        try:
            settings = Settings.load()
            target = knuten.private_channel(settings, job["channel"])
        except (OSError, ValueError, KeyError, TypeError, httpx.HTTPError):
            raise HTTPException(503, "Could not confirm the private Knuten channel.")
        signature = digest([actor.user_id, actor.workspace, target["workspace_id"], target["id"], target["name"], content])
        return settings, target["id"], dict(content=content, channel=target["name"], digest=signature)

    @api.get("/jobs/{key}/discuss")
    def discussion_preview(key: str, actor=Depends(owner)):
        return approval_receipt(key, actor)[2]

    @api.post("/jobs/{key}/discuss", status_code=201)
    def discuss(key: str, confirmation: str = Body("", embed=True), actor=Depends(owner)):
        settings, target_id, preview = approval_receipt(key, actor)
        if confirmation != preview["digest"]:
            raise HTTPException(409, "Confirm the exact receipt and channel before posting.")
        try:
            if not db.claim_discussion(key):
                raise HTTPException(409, "Already submitted. Check the Knuten channel.")
            message_id = knuten.post(settings, target_id, preview["content"])
            db.confirm_discussion(key, message_id)
            return {"id": message_id}
        except (OSError, ValueError, KeyError, httpx.HTTPError):
            raise HTTPException(503, "Delivery unconfirmed. Check the Knuten channel.")

    return api
