"""Desktop API behind the same origin and host checks as Cutover."""
import subprocess
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException

from . import erp, exports, knuten, purchasing, register
from .requests import General
from .engine import Engine, Request, inputs
from .github import repository
from .journal import Journal
from .model import ENDPOINT
from .requests import Decision, Memory, Purchase
from .settings import Settings
from .teams import Goal, plan


def routes(root):
    api = APIRouter(prefix="/api/work")
    db = Journal(root)
    runner = Engine(db)
    db.recover()

    @api.get("/jobs")
    def jobs():
        return db.jobs()

    @api.get("/jobs/{key}")
    def detail(key: str):
        try:
            return db.read(key)
        except KeyError:
            raise HTTPException(404, "Unknown run.")

    @api.post("/jobs", status_code=202)
    def start(request: Request):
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
    def memory(channel: Literal["sales", "procurement", "general"]):
        try:
            return knuten.memories(Settings.load(), channel)
        except (OSError, httpx.HTTPError, ValueError, KeyError):
            raise HTTPException(503, "Could not read Knuten. Check your local connection.")

    @api.post("/memory/{channel}", status_code=201)
    def remember(channel: Literal["sales", "procurement", "general"], item: Memory):
        try:
            return {"id": knuten.remember(Settings.load(), channel, item.title, item.summary)}
        except (OSError, httpx.HTTPError, ValueError, KeyError):
            raise HTTPException(503, "Could not confirm the entry. Refresh Knuten before retrying.")

    @api.post("/jobs/{key}/decide")
    def decide(key: str, body: Decision):
        job = detail(key)
        if job["status"] != "review":
            raise HTTPException(409, "This run is not awaiting review.")
        if job["channel"] == "procurement" and body.approve:
            try:
                purchasing.verify(Purchase(**job["inputs"]), register.read(), job["outcome"]["winner"])
            except (ValueError, OSError):
                raise HTTPException(409, "Supplier check failed. Refresh the register and recheck quotes.")
        if not db.decide(key, body.approve, body.reviewer, body.note):
            raise HTTPException(409, "The draft already has a decision.")
        return detail(key)

    @api.post("/jobs/{key}/rehearse")
    def rehearse(key: str):
        job = detail(key)
        if job["channel"] != "procurement" or job["status"] not in ("review", "approved"):
            raise HTTPException(409, "Select a valid purchase request.")
        try:
            winner = job["outcome"]["winner"]
            purchasing.verify(Purchase(**job["inputs"]), register.read(), winner)
            return erp.preview(job["brief"], winner)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise HTTPException(409, "Could not verify the draft. Check Tryton and the current register.")

    @api.post("/jobs/{key}/retry", status_code=202)
    def retry(key: str):
        job = detail(key)
        if job["status"] in ("running", "queued"):
            raise HTTPException(409, "Wait for the active run to finish or stop it.")
        return {"id": runner.submit(inputs.validate_python(job["inputs"]), parent=key)}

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
    def evidence(key: str):
        return exports.evidence(detail(key))

    @api.get("/jobs/{key}/prospects")
    def prospects(key: str):
        job = detail(key)
        if job["channel"] != "sales" or job["status"] != "approved":
            raise HTTPException(409, "Approve the campaign first.")
        return exports.campaign(job)

    @api.get("/jobs/{key}/emails")
    def emails(key: str):
        job = detail(key)
        if job["channel"] != "sales" or job["status"] != "approved":
            raise HTTPException(409, "Approve the campaign first.")
        return exports.email_drafts(job)

    @api.get("/jobs/{key}/purchase")
    def purchase(key: str):
        job = detail(key)
        if job["channel"] != "procurement" or job["status"] != "approved":
            raise HTTPException(409, "Approve the request first.")
        try:
            purchasing.verify(Purchase(**job["inputs"]), register.read(), job["outcome"]["winner"])
        except (OSError, ValueError):
            raise HTTPException(409, "The register changed. Recheck quotes before exporting.")
        return exports.purchase(job)

    @api.get("/jobs/{key}/deliverable")
    def deliverable(key: str):
        job = detail(key)
        if job["channel"] != "general" or job["status"] != "approved":
            raise HTTPException(409, "Approve the team's work first.")
        return exports.deliverable(job)

    @api.post("/jobs/{key}/revise", status_code=202)
    def revise(key: str, body: General):
        detail(key)
        try:
            new_id = db.revise(key, body)
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        runner.pool.submit(runner.execute, new_id)
        return {"id": new_id}

    @api.post("/jobs/{key}/discuss", status_code=201)
    def discuss(key: str):
        job = detail(key)
        if job["status"] != "approved":
            raise HTTPException(409, "Only approved reviews can be shared.")
        try:
            settings = Settings.load()
            content = f"Relay review {key} · {job['brief']}\nApproved by {job['decision']['reviewer']}"
            if not db.claim_discussion(key):
                raise HTTPException(409, "Already submitted. Check the Knuten channel.")
            message_id = knuten.post(settings, job["channel"], content)
            db.confirm_discussion(key, message_id)
            return {"id": message_id}
        except (OSError, ValueError, KeyError, httpx.HTTPError):
            raise HTTPException(503, "Delivery unconfirmed. Check the Knuten channel.")

    return api
