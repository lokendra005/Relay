"""Run one operator-approved team with live local services."""
from contextvars import copy_context
from functools import partial
from typing import Annotated
from concurrent.futures import ThreadPoolExecutor

import httpx
from pydantic import Field, TypeAdapter

from . import knuten, policy, purchasing, sales, teams
from .channels import TEAM_CHANNELS
from .requests import General, Purchase, Sales
from .settings import Settings
from .requirements import check_outputs, forbidden_text, required_text

Request = Annotated[General | Purchase | Sales, Field(discriminator="channel")]
inputs = TypeAdapter(Request)
workers = {**dict.fromkeys(TEAM_CHANNELS, teams), "sales": sales, "procurement": purchasing}


class Engine:
    def __init__(self, journal):
        self.journal = journal
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="relay")

    def submit(self, request, parent=None):
        key = self.journal.create(request.channel, request.brief, request.model_dump(), parent)
        self.pool.submit(copy_context().run, self.execute, key)
        return key

    def execute(self, key):
        db = self.journal
        if not db.start(key):
            return
        record = partial(db.record, key)
        try:
            settings = Settings.load()
            request = inputs.validate_python(db.read(key)["inputs"])
            context = [] if isinstance(request, General) and not request.memory_ids else knuten.memories(settings, request.channel)
            if isinstance(request, General):
                context = teams.selected_decisions(request.memory_ids, context)
            record("Knuten", f"Loaded {len(context)} memory entries.", context)
            required = required_text(context, request.must_include if isinstance(request, General) else ())
            status, outcome = workers[request.channel].run(settings, request, context, record)
            if required:
                outcome["required_text"] = required
            forbidden = forbidden_text(context)
            if forbidden:
                outcome["forbidden_text"] = forbidden
            if status == "review":
                issues = check_outputs(request.channel, outcome, required)
                if not issues:
                    issues = policy.verify(settings, context, request.channel, outcome, creating=True, brief=request.brief)
                if issues:
                    record("Knuten check", "Revise the draft before approval.", issues)
                    outcome["missing"] = issues
                    status = "blocked"
            db.finish(key, status, outcome)
        except InterruptedError:
            return
        except (FileNotFoundError, httpx.HTTPError) as exc:
            db.finish(key, "failed", {"error": "Check local connections, model and workspace credentials.",
                                      "reason": type(exc).__name__})
        except Exception as exc:
            message = str(exc) if type(exc) is ValueError else "Execution failed. Check the inputs and retry."
            db.finish(key, "failed", {"error": message, "reason": type(exc).__name__})
