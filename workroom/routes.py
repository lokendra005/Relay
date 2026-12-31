"""Desktop API. Included behind the same origin and host checks as Cutover."""
from fastapi import APIRouter, HTTPException

import httpx
from .settings import Settings
from .teams import Goal, plan
from typing import Literal
from . import knuten
from .engine import Engine, Request
from .journal import Journal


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

    return api
