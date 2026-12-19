"""In-browser transport for the hosted demo: the same routes as api.py, dispatched in Pyodide.

The console's fetch layer calls dispatch(method, path, body_json) instead of HTTP. Everything below it
(dispatcher, sandbox, scan, repair) is the same Python that the local FastAPI server runs, on SQLite
files in the browser's in-memory filesystem. Live Crustdata and model calls are unavailable here.
"""
from __future__ import annotations

import json
import re
import traceback

import evidence
import register
import repair
import scan as scanner
from contracts import (ApplyRequest, ApproveRequest, CorrectRequest, CreateCase, ExternalEdit, FaultRequest,
                       IdentifyRequest, Invalid, NotFound, PreviewRequest, RelayError, RunRequest, ScanRequest,
                       scale_scenario, w1_scenario)
from journal import case_lock
from tools import Relay
from views import build_report, build_state
from workers import run_scenario

SCENARIOS = {"aster": w1_scenario, "W1": w1_scenario, "scale": scale_scenario}
OPERATOR = "operator"
FAULT_OPS = {"RELEASE_HOLD": "release_hold", "PAUSE_ORDER": "pause_order"}
relay = Relay("/tmp/relay.db", "/tmp/dest.db")
ROUTES = []


def route(method, pattern):
    def deco(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn))
        return fn
    return deco


@route("GET", "/health")
def health(body):
    return {"ok": True, "service": "relay", "version": "v2", "agent_mode": "scripted", "runtime": "browser"}


@route("POST", "/cases")
def create_case(body):
    b = CreateCase(**body)
    if b.scenario not in SCENARIOS:
        raise Invalid("unknown scenario")
    cid = relay.create_case(SCENARIOS[b.scenario](), b.label)
    bid, rev = register.batch_of(relay.journal, cid)
    return {"case_id": cid, "batch_id": bid, "register_revision": rev}


@route("GET", "/cases")
def list_cases(body):
    return [{k: c[k] for k in ("case_id", "scenario", "label", "revision", "created_at")} for c in relay.journal.cases()]


@route("POST", "/cases/(?P<cid>[^/]+)/run")
def run(body, cid):
    relay.journal.case(cid)
    b = RunRequest(**body)
    with case_lock(cid):
        return run_scenario(relay, cid, b.request_key, b.mode)


@route("POST", "/cases/(?P<cid>[^/]+)/scan")
def do_scan(body, cid):
    relay.journal.case(cid)
    return scanner.run_scan(relay.journal, relay.sandbox, cid, ScanRequest(**body).batch_id, trigger="on_demand")


@route("GET", "/cases/(?P<cid>[^/]+)/state")
def state(body, cid):
    return build_state(relay, cid)


@route("GET", "/cases/(?P<cid>[^/]+)/findings/(?P<fid>[^/]+)")
def finding(body, cid, fid):
    f = scanner.finding(relay.journal, fid)
    if f["case_id"] != cid:
        raise NotFound("finding not in this case")
    row = next((r for r in register.requests(relay.journal, cid) if r["request_id"] == f["request_id"]), None)
    latest = scanner.latest_scan(relay.journal, cid)
    return {"finding": f, "register_row": row, "receipt": relay.receipt(f["decision_id"]) if f["decision_id"] else None,
            "consumed_alias": (f["explanation"] or {}).get("consumed_alias"),
            "is_current": bool(latest and latest["scan_id"] == f["scan_id"]),
            "alias_heads": {k: v for k, v in relay.journal.heads(cid).items() if k.startswith("alias:")}}


@route("GET", "/cases/(?P<cid>[^/]+)/decisions/(?P<did>[^/]+)")
def decision(body, cid, did):
    return relay.receipt(did)


@route("POST", "/cases/(?P<cid>[^/]+)/identify")
def identify(body, cid):
    b = IdentifyRequest(**body)
    if not b.name and not b.domain:
        raise Invalid("a public name or domain is required")
    res = evidence.lookup(b.name, b.domain, live=not b.simulated)
    row = next((r for r in register.requests(relay.journal, cid) if r["alias"] == "Services"), None)
    res["comparison"] = evidence.compare(res.get("candidates", []), row or {})
    return res


@route("POST", "/cases/(?P<cid>[^/]+)/correct")
def correct(body, cid):
    return repair.correct(relay, cid, CorrectRequest(**body), actor=OPERATOR)


@route("POST", "/cases/(?P<cid>[^/]+)/preview")
def preview(body, cid):
    b = PreviewRequest(**body)
    return repair.preview(relay, cid, b.correction_id, b.scan_id)


@route("GET", "/cases/(?P<cid>[^/]+)/plans/(?P<pid>[^/]+)")
def plan(body, cid, pid):
    return repair.plan_view(relay, pid)


@route("POST", "/cases/(?P<cid>[^/]+)/plans/(?P<pid>[^/]+)/approve")
def approve(body, cid, pid):
    return repair.approve(relay, cid, pid, ApproveRequest(**body), actor=OPERATOR)


@route("POST", "/cases/(?P<cid>[^/]+)/plans/(?P<pid>[^/]+)/apply")
def apply(body, cid, pid):
    out = repair.apply(relay, cid, pid, ApplyRequest(**body).digest, actor=OPERATOR)
    return out | {"report_id": out["report"].get("report_id")}


@route("POST", "/cases/(?P<cid>[^/]+)/reconcile")
def reconcile(body, cid):
    return {"effects": relay.reconcile(cid)}


@route("GET", "/cases/(?P<cid>[^/]+)/report")
def report(body, cid):
    return build_report(relay, cid)


@route("POST", "/cases/(?P<cid>[^/]+)/sandbox/external-edit")
def external_edit(body, cid):
    b = ExternalEdit(**body)
    return relay.sandbox.external_edit(cid, b.resource, b.status, b.amount_paise)


@route("POST", "/cases/(?P<cid>[^/]+)/sandbox/faults")
def faults(body, cid):
    b = FaultRequest(**body)
    if b.lose_ack_on:
        relay.sandbox.set_fault(cid, "lose_ack", FAULT_OPS.get(b.lose_ack_on, b.lose_ack_on))
    relay.sandbox.set_read_fault(cid, b.read_fault)
    return {"ok": True, "read_fault": b.read_fault}


import tt_routes  # noqa: E402

for _m, _p, _fn in tt_routes.ROUTES:
    ROUTES.append((_m, re.compile("^" + _p + "$"), (lambda f: lambda body, **kw: f(relay, body, **kw))(_fn)))


def dispatch(method: str, path: str, body_json: str = "") -> str:
    body = json.loads(body_json) if body_json else {}
    path, _, query = path.partition("?")
    from urllib.parse import parse_qs, unquote
    path = unquote(path)
    for m, rx, fn in ROUTES:
        mt = rx.match(path)
        if m == method and mt:
            try:
                kw = mt.groupdict()
                if query and path.endswith("/evidence") and m == "GET":
                    kw["q"] = (parse_qs(query).get("q") or [""])[0]
                return json.dumps({"status": 200, "body": fn(body, **kw)}, default=str)
            except RelayError as e:
                return json.dumps({"status": e.status, "body": {"code": e.code, "message": str(e),
                                                                "retryable": e.retryable, "detail": e.detail}}, default=str)
            except Exception as e:  # validation and anything unexpected: visible, never a fake success
                code = "INVALID" if type(e).__name__ == "ValidationError" else "INTERNAL"
                return json.dumps({"status": 422 if code == "INVALID" else 500,
                                   "body": {"code": code, "message": str(e)[:300], "retryable": False,
                                            "detail": {"trace": traceback.format_exc()[-600:]} if code == "INTERNAL" else {}}})
    return json.dumps({"status": 404, "body": {"code": "NOT_FOUND", "message": f"no route {method} {path}",
                                               "retryable": False, "detail": {}}})
