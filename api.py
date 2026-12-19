"""Relay v2 local API + console. One trusted local operator; do not expose publicly.

    python -m uvicorn api:app --host 127.0.0.1 --port 8000 --workers 1
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import evidence
import register
import repair
import scan as scanner
from contracts import (ApplyRequest, ApproveRequest, CorrectRequest, CreateCase, DecisionStatus, Disposition,
                       EffectState, ExternalEdit, FaultRequest, IdentifyRequest, Invalid, NotFound, PreviewRequest,
                       RelayError, RunRequest, ScanRequest, StepState, digest, rupees, scale_scenario, w1_scenario)
from journal import case_lock
from tools import Relay
from workers import run_scenario

ROOT = Path(__file__).parent
SCENARIOS = {"aster": w1_scenario, "W1": w1_scenario, "scale": scale_scenario}
OPERATOR = "operator"          # bound on the server; never accepted from a request
FAULT_OPS = {"RELEASE_HOLD": "release_hold", "PAUSE_ORDER": "pause_order", "REGISTER_SUPPLIER": "create_supplier",
             "ESCALATE_NOTICE": "create_review_task"}


def err(code: str, message: str, status: int, retryable: bool = False, detail: Any = None) -> JSONResponse:
    return JSONResponse({"code": code, "message": message, "retryable": retryable, "detail": detail or {}},
                        status_code=status)


def create_app(data_dir: str | None = None, relay: Relay | None = None) -> FastAPI:
    if relay is None:
        data = Path(data_dir or os.environ.get("RELAY_DATA_DIR", ROOT / "data"))
        data.mkdir(parents=True, exist_ok=True)
        relay = Relay(str(data / "relay.db"), str(data / "dest.db"))
    app = FastAPI(title="Relay v2", version="2.0")
    app.state.relay = relay

    @app.exception_handler(RelayError)
    async def relay_error(_: Request, e: RelayError):
        return err(e.code, str(e), e.status, e.retryable, e.detail)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, e: RequestValidationError):
        return err("INVALID", "invalid payload", 422, False, {"errors": [str(x.get("msg")) for x in e.errors()]})

    def case(cid: str) -> dict:
        return relay.journal.case(cid)

    @app.get("/health")
    def health():
        return {"ok": True, "service": "relay", "version": "v2", "agent_mode": "scripted",
                "model_available": bool(os.environ.get("ANTHROPIC_API_KEY")),
                "crustdata_configured": bool(os.environ.get("CRUSTDATA_API_KEY"))}

    # ------------------------------------------------------------------ cases, run, scan
    @app.post("/cases")
    def create_case(body: CreateCase):
        if body.scenario not in SCENARIOS:
            raise Invalid("unknown scenario")
        cid = relay.create_case(SCENARIOS[body.scenario](), body.label)
        b, rev = register.batch_of(relay.journal, cid)
        return {"case_id": cid, "batch_id": b, "register_revision": rev}

    @app.get("/cases")
    def list_cases():
        return [{k: c[k] for k in ("case_id", "scenario", "label", "revision", "created_at")}
                for c in relay.journal.cases()]

    @app.post("/cases/{case_id}/run")
    def run(case_id: str, body: RunRequest):
        case(case_id)
        with case_lock(case_id):
            return run_scenario(relay, case_id, body.request_key, body.mode)

    @app.post("/cases/{case_id}/scan")
    def do_scan(case_id: str, body: ScanRequest):
        case(case_id)
        with case_lock(case_id):
            return scanner.run_scan(relay.journal, relay.sandbox, case_id, body.batch_id, trigger="on_demand")

    @app.get("/cases/{case_id}/state")
    def state(case_id: str):
        return build_state(relay, case_id)

    @app.get("/cases/{case_id}/findings/{finding_id}")
    def finding(case_id: str, finding_id: str):
        f = scanner.finding(relay.journal, finding_id)
        if f["case_id"] != case_id:
            raise NotFound("finding not in this case")
        row = next((r for r in register.requests(relay.journal, case_id) if r["request_id"] == f["request_id"]), None)
        receipt = relay.receipt(f["decision_id"]) if f["decision_id"] else None
        latest = scanner.latest_scan(relay.journal, case_id)
        return {"finding": f, "register_row": row, "receipt": receipt,
                "consumed_alias": (f["explanation"] or {}).get("consumed_alias"),
                "is_current": bool(latest and latest["scan_id"] == f["scan_id"]),
                "alias_heads": {k: v for k, v in relay.journal.heads(case_id).items() if k.startswith("alias:")}}

    @app.get("/cases/{case_id}/decisions/{decision_id}")
    def decision(case_id: str, decision_id: str):
        if relay.journal.decision(decision_id)["case_id"] != case_id:
            raise NotFound("decision not in this case")
        return relay.receipt(decision_id)

    # ------------------------------------------------------------------ identity
    @app.post("/cases/{case_id}/identify")
    def identify(case_id: str, body: IdentifyRequest):
        case(case_id)
        if not body.name and not body.domain:
            raise Invalid("a public name or domain is required")
        res = evidence.lookup(body.name, body.domain, live=not body.simulated)
        reg_row = next((r for r in register.requests(relay.journal, case_id) if r["alias"] == "Services"), None)
        res["comparison"] = evidence.compare(res.get("candidates", []), reg_row or {})
        with relay.journal.tx() as c:
            relay.journal.event(c, case_id, "identify", {"source": res["source"], "status": res["status"]})
        return res

    @app.post("/cases/{case_id}/correct")
    def correct(case_id: str, body: CorrectRequest):
        case(case_id)
        return repair.correct(relay, case_id, body, actor=OPERATOR)

    # ------------------------------------------------------------------ plans
    @app.post("/cases/{case_id}/preview")
    def preview(case_id: str, body: PreviewRequest):
        case(case_id)
        return repair.preview(relay, case_id, body.correction_id, body.scan_id)

    @app.get("/cases/{case_id}/plans/{plan_id}")
    def plan(case_id: str, plan_id: str):
        p = repair.plan_view(relay, plan_id)
        if p["case_id"] != case_id:
            raise NotFound("plan not in this case")
        return p

    @app.post("/cases/{case_id}/plans/{plan_id}/approve")
    def approve(case_id: str, plan_id: str, body: ApproveRequest):
        return repair.approve(relay, case_id, plan_id, body, actor=OPERATOR)

    @app.post("/cases/{case_id}/plans/{plan_id}/apply")
    def apply(case_id: str, plan_id: str, body: ApplyRequest):
        out = repair.apply(relay, case_id, plan_id, body.digest, actor=OPERATOR)
        return out | {"report_id": out["report"].get("report_id")}

    @app.post("/cases/{case_id}/reconcile")
    def reconcile(case_id: str):
        case(case_id)
        return {"effects": relay.reconcile(case_id)}

    @app.get("/cases/{case_id}/report")
    def report(case_id: str):
        return build_report(relay, case_id)

    # ------------------------------------------------------------------ labelled simulation controls
    @app.post("/cases/{case_id}/sandbox/external-edit")
    def external_edit(case_id: str, body: ExternalEdit):
        case(case_id)
        row = relay.sandbox.external_edit(case_id, body.resource, body.status, body.amount_paise)
        with relay.journal.tx() as c:
            relay.journal.event(c, case_id, "outside_edit", {"resource": body.resource, "status": body.status})
        return row

    @app.post("/cases/{case_id}/sandbox/faults")
    def faults(case_id: str, body: FaultRequest):
        case(case_id)
        if body.lose_ack_on:
            relay.sandbox.set_fault(case_id, "lose_ack", FAULT_OPS.get(body.lose_ack_on, body.lose_ack_on))
        if body.fail_before_write:
            relay.sandbox.set_fault(case_id, "fail_before_write", FAULT_OPS.get(body.fail_before_write, body.fail_before_write))
        relay.sandbox.set_read_fault(case_id, body.read_fault)
        return {"ok": True, "read_fault": body.read_fault}

    # ------------------------------------------------------------------ Time Travel (shared route table)
    from pydantic import ValidationError
    import re as _re
    import tt_routes

    @app.exception_handler(ValidationError)
    async def invalid_model(_: Request, e: ValidationError):
        return err("INVALID", "invalid payload", 422, False, {"errors": [str(x.get("msg")) for x in e.errors()]})

    def _mount(method: str, pattern: str, fn):
        path = _re.sub(r"\(\?P<(\w+)>\[\^/\]\+\)", r"{\1}", pattern)

        async def endpoint(request: Request):
            body = {}
            if method == "POST":
                raw = await request.body()
                body = __import__("json").loads(raw) if raw else {}
            params = dict(request.path_params)
            if method == "GET" and "q" in request.query_params and fn is tt_routes.evidence_list:
                params["q"] = request.query_params["q"]
            return fn(relay, body, **params)

        endpoint.__name__ = f"tt_{fn.__name__}_{method.lower()}"
        app.add_api_route(path, endpoint, methods=[method])

    for _m, _p, _fn in tt_routes.ROUTES:
        _mount(_m, _p, _fn)

    # ------------------------------------------------------------------ MCP control plane, events, studio
    import agent_sessions as AS
    import company
    import mcp_server
    from fastapi.responses import StreamingResponse

    @app.post("/cases/{case_id}/agent-sessions")
    def issue_session(case_id: str, body: dict):
        """Operator control plane: issue one agent credential (returned once). Never available over MCP."""
        return AS.issue(relay, case_id, str(body.get("agent_id") or "external-agent"), str(body.get("role") or ""),
                        body.get("request_id"), mode=str(body.get("mode") or "reproducible"))

    @app.post("/cases/{case_id}/agent-sessions/{session_id}/complete")
    def complete_session(case_id: str, session_id: str):
        AS.complete(relay, session_id)
        return {"ok": True}

    @app.get("/cases/{case_id}/agent-sessions")
    def list_sessions(case_id: str):
        case(case_id)
        return AS.sessions(relay, case_id)

    @app.get("/cases/{case_id}/mcp-calls")
    def mcp_calls(case_id: str, after: float = 0):
        case(case_id)
        return AS.calls(relay, case_id, after)

    def _events(case_id: str, after: int, limit: int = 500) -> list[dict]:
        with relay.journal.connect() as c:
            rows = c.execute("SELECT * FROM events WHERE case_id=? AND seq>? ORDER BY seq LIMIT ?",
                             (case_id, after, limit)).fetchall()
        import json as _j
        return [{"id": f"evt_{r['seq']}", "seq": r["seq"], "kind": r["kind"], "at": r["at"], "case_id": case_id,
                 "run_id": (_j.loads(r["payload"]) or {}).get("run_id"), "payload": _j.loads(r["payload"])} for r in rows]

    @app.get("/cases/{case_id}/events")
    def events(case_id: str, after: int = 0, limit: int = 500):
        case(case_id)
        return _events(case_id, after, min(limit, 2000))

    @app.get("/cases/{case_id}/events/stream")
    async def event_stream(case_id: str, request: Request, after: int = 0):
        """Server-Sent Events from the persisted journal. Reconnect with Last-Event-ID (evt_<seq>) to resume
        without duplicates; every event has a stable id, sequence number, timestamp and run association."""
        case(case_id)
        import asyncio as _a
        import json as _j
        last = request.headers.get("last-event-id")
        cursor = int(last.split("_")[-1]) if last and last.split("_")[-1].isdigit() else after

        async def gen():
            nonlocal cursor
            yield "retry: 1500\n\n"
            idle = 0
            while not await request.is_disconnected():
                batch = _events(case_id, cursor)
                for e in batch:
                    cursor = e["seq"]
                    yield f"id: {e['id']}\nevent: relay\ndata: {_j.dumps(e, default=str)}\n\n"
                idle = 0 if batch else idle + 1
                if idle and idle % 50 == 0:
                    yield ": keep-alive\n\n"
                await _a.sleep(0.15)
        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/studio/status")
    def studio_status():
        ok, why = company.model_status()
        mcp_up = False
        try:
            import httpx as _h
            r = _h.get(company.MCP_URL, timeout=1.0, headers={"Accept": "text/event-stream"})
            mcp_up = r.status_code in (200, 400, 401, 403, 405, 406)
        except Exception:
            mcp_up = False
        return {"company": company.COMPANY, "instruction": company.DEFAULT_INSTRUCTION, "mcp_url": company.MCP_URL,
                "mcp_up": mcp_up, "live_available": ok, "live_note": why if not ok else f"model {why}",
                "agents": {r: {"id": v[0], "name": v[1], "title": v[2], "tools": AS.ROLE_TOOLS[r]}
                           for r, v in company.AGENTS.items()}}

    @app.post("/studio/run")
    def studio_run(body: dict):
        return company.start(relay, str(body.get("mode") or "reproducible"),
                             str(body.get("instruction") or company.DEFAULT_INSTRUCTION))

    @app.get("/studio/runs")
    def studio_runs():
        return [{k: c[k] for k in ("case_id", "label", "created_at")} for c in relay.journal.cases()
                if c["label"] == company.COMPANY]

    @app.post("/studio/{case_id}/verify")
    def studio_verify(case_id: str):
        case(case_id)
        with case_lock(case_id):
            return mcp_server.verify_outcome(relay, case_id, by="relay")

    @app.get("/studio/{case_id}/status")
    def studio_case_status(case_id: str):
        case(case_id)
        return mcp_server.execution_status(relay, case_id)

    @app.get("/studio")
    def studio_page():
        return FileResponse(ROOT / "static" / "studio.html")

    app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")

    @app.get("/")
    def index():
        return FileResponse(ROOT / "static" / "index.html")

    return app


from views import build_report, build_state  # noqa: E402


app = create_app()
