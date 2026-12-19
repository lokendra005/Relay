"""Relay MCP server: a standards-compatible adapter onto the existing Relay runtime.

    External agent -> MCP client -> this server -> trusted dispatcher (tools.Relay) -> pure rules
    -> decision receipt -> sandbox destination -> readback -> journal events

Transports: Streamable HTTP at http://127.0.0.1:8400/mcp (official `mcp` SDK, low-level Server), or stdio
with RELAY_AGENT_TOKEN. Every request is authenticated by a server-issued agent credential; the session
binding (case, run, role, goal, allowlist) lives in agent_sessions. Tools are filtered at discovery and
checked again at execution. No tool runs code, SQL, shell commands or forwards to arbitrary servers.

    python mcp_server.py                 # HTTP on 127.0.0.1:8400 (RELAY_DATA_DIR shared with the API)
    RELAY_AGENT_TOKEN=... python mcp_server.py --stdio
"""
from __future__ import annotations

import os
import time
from typing import Any, Callable, Optional

import anyio
import mcp.types as T
from mcp.server.lowlevel import Server
from pydantic import BaseModel, Field, ValidationError

import agent_sessions as A
import register
import scan as scanner
import timetravel as tt
from contracts import Denied, Invalid, NotFound, RelayError, canonical, rupees
from journal import loads, new_id
from tools import Relay

PROTOCOL_NOTE = "Relay MCP adapter v1 (MCP Python SDK; protocol negotiated at initialize)"
MAX_RESULT = 12_000


# ====================================================================== typed inputs
class NoArgs(BaseModel):
    pass


class SearchCompany(BaseModel):
    company_name: Optional[str] = Field(None, description="Public company name to identify")
    domain: Optional[str] = Field(None, description="Public website domain, e.g. example.com")
    crustdata_company_id: Optional[str] = Field(None, description="Crustdata company ID (integer)")
    live: bool = Field(False, description="Use the live Crustdata API (needs a server key). Default: labelled simulated evidence")


class ReadMapping(BaseModel):
    supplier_alias: str = Field(min_length=1, description="Operational supplier alias, e.g. 'Services'")


class HandleIn(BaseModel):
    evidence_handle: str = Field(min_length=3, description="Evidence handle returned by an earlier read in this session")


class EnsureSupplier(BaseModel):
    evidence_handle: str = Field(min_length=3, description="Handle from read_supplier_mapping for the assigned alias")
    payment_terms: str = Field(min_length=2, description="Requested payment terms, e.g. net30")


class SupplierDetails(BaseModel):
    supplier_reference: Optional[str] = Field(None, description="Supplier ID handed over by sourcing, e.g. S1 (checked)")


class Eligibility(BaseModel):
    supplier_handle: str = Field(min_length=3, description="Handle from get_supplier_details")


class CreatePO(BaseModel):
    po_id: str = Field(min_length=1)
    amount_inr: int = Field(gt=0, description="Order amount in whole rupees")
    supplier_handle: str = Field(min_length=3)
    policy_handle: str = Field(min_length=3, description="Handle from get_purchase_eligibility")


class GetPO(BaseModel):
    po_id: str = Field(min_length=1)


class Notice(BaseModel):
    notice_id: str = Field(min_length=1)
    order_handle: str = Field(min_length=3, description="Handle from get_purchase_order for the assigned order")


class Reserve(BaseModel):
    hold_id: str = Field(min_length=1)
    order_handle: str = Field(min_length=3)
    budget_handle: str = Field(min_length=3, description="Handle from get_available_budget")


class GetHold(BaseModel):
    hold_id: str = Field(min_length=1)


class History(BaseModel):
    request_id: Optional[str] = None


class EvidenceQ(BaseModel):
    evidence_id: Optional[str] = Field(None, description="e.g. alias:Services; omit to list")


class SimRef(BaseModel):
    simulation_id: Optional[str] = None


class SimulateCorrection(BaseModel):
    fact_key: str
    proposed: dict[str, Any]
    change_type: str = Field("HISTORICAL_CORRECTION",
                             pattern="^(HISTORICAL_CORRECTION|NEW_INFORMATION|POLICY_CHANGE|DISPUTED_EVIDENCE)$")
    reason: str = Field(min_length=3)
    source_ref: str = Field(min_length=1)


# ====================================================================== helpers
def _task(relay: Relay, s: dict):
    return next((t for t in relay.tasks(s["case_id"]) if t.request_id == s["request_id"]), None)


def _need_run(s: dict) -> str:
    if not s["run_id"]:
        raise Denied("this session is not bound to an agent run", code="NO_RUN")
    return s["run_id"]


def _handle(relay: Relay, s: dict, hid: str, prefix: str = "") -> dict:
    with relay.journal.connect() as c:
        r = c.execute("SELECT * FROM handles WHERE handle_id=?", (hid,)).fetchone()
    if not r or r["case_id"] != s["case_id"]:
        raise Invalid("unknown evidence handle", code="INVALID_HANDLE")
    if r["run_id"] != s["run_id"]:
        raise Denied("evidence handle belongs to another agent run", code="HANDLE_NOT_BOUND_TO_RUN")
    if prefix and not r["node"].startswith(prefix):
        raise Invalid(f"handle is {r['node']}, expected {prefix}…", code="WRONG_HANDLE_KIND")
    return dict(r) | {"value": loads(r["value"])}


def _verification_status(relay: Relay, case_id: str, key: str) -> str:
    try:
        return next(v for v in tt.versions(relay, case_id, key) if v["is_head"])["verification_status"]
    except Exception:
        return "UNKNOWN"


def _receipt_out(relay: Relay, rc: dict) -> dict:
    eff = rc.get("effect") or {}
    own = eff and eff.get("decision_id") == rc["decision_id"]
    rb = rc.get("readback") or {}
    return {"decision_id": rc["decision_id"], "request_id": rc["request_id"], "disposition": rc["disposition"],
            "reason_code": rc["reason"], "write_performed": bool(own and eff.get("claim_state") == "APPLIED"),
            "resource": eff.get("external_ref") if eff else None, "resource_version": rb.get("version") if own else None,
            "verified_state": {k: rb.get(k) for k in ("status", "supplier_id", "vendor_id", "po_id", "hold_id",
                                                       "notice_id", "amount_paise") if k in rb} if own else None,
            "reused_resource": eff.get("external_ref") if eff and not own else None,
            "goal_status": rc["goal_status"], "policy_version": rc["policy_version"], "rule_version": rc["rule_version"]}


def _propose(relay: Relay, s: dict, call: dict, tool: str, args: dict, handles: list[str], reason: str) -> dict:
    rc = relay.propose(_need_run(s), tool, args, handles, tool_call_id=call["call_id"], reason_code=reason)
    out = _receipt_out(relay, rc)
    call["decision_id"] = rc["decision_id"]
    call["write"] = out["write_performed"]
    call["resource"] = out["resource"] or out["reused_resource"]
    call["resource_version"] = out["resource_version"]
    call["parents"] = sorted({e["src"][4:] for e in rc["inbound_edges"] if e["src"].startswith("dec:")})
    call["evidence"] = [{"node": e["src"], "version": e["src_revision"], "field": e["field_path"],
                         "dependency": "VERIFIED_DEPENDENCY" if e["kind"] == "hard" else "POSSIBLE_INFLUENCE"}
                        for e in rc["inbound_edges"]]
    call["decision"] = out
    return out


# ====================================================================== tool handlers
def t_list_tasks(relay, s, a, call):
    tasks = [t.model_dump(mode="json", exclude_none=True) | {"assign_to": A.TASK_ROLE[t.task]} for t in relay.tasks(s["case_id"])]
    reg = [{"request_id": r["request_id"], "legal_name": r["legal_name"], "terms": r["terms"]}
           for r in register.requests(relay.journal, s["case_id"])]
    return {"case_id": s["case_id"], "tasks": tasks, "approved_requests": reg,
            "note": "Read-only. The approved register cannot be changed through MCP."}


def t_search_company(relay, s, a: SearchCompany, call):
    import evidence
    if not (a.company_name or a.domain or a.crustdata_company_id):
        raise Invalid("company_name, domain or crustdata_company_id is required")
    res = evidence.lookup(a.company_name, a.domain, live=a.live, company_id=a.crustdata_company_id)
    tt.ensure_schema(relay)
    eid = new_id("ext")
    with relay.journal.tx() as c:
        c.execute("INSERT INTO external_evidence VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (eid, s["case_id"], None, res.get("source"), res.get("label"),
                   canonical({"name": a.company_name, "domain": a.domain, "company_id": a.crustdata_company_id}),
                   res.get("status"), canonical(res.get("candidates", [])), time.time(), canonical({})))
    call["evidence"] = [{"node": f"external:{eid}", "version": None, "field": "candidates", "dependency": "POSSIBLE_INFLUENCE"}]
    return {"source": res.get("source"), "label": res.get("label"), "status": res.get("status"),
            "error": res.get("error"), "evidence_ref": eid,
            "candidates": [{k: c.get(k) for k in ("company_id", "name", "primary_domain", "confidence_score", "matched_on")}
                           for c in res.get("candidates", [])],
            "note": "Advisory public evidence. It does not change internal mappings or approvals."}


def t_read_mapping(relay, s, a: ReadMapping, call):
    h = relay.read_fact(_need_run(s), f"alias:{a.supplier_alias}")
    call["evidence"] = [{"node": h["node"], "version": h["revision"], "field": "vendor_id", "dependency": "OBSERVED_READ"}]
    return {"supplier_alias": a.supplier_alias, "vendor_id": h["value"].get("vendor_id"),
            "display": h["value"].get("display"), "mapping_revision": h["revision"], "evidence_handle": h["handle"],
            "verification_status": _verification_status(relay, s["case_id"], f"alias:{a.supplier_alias}")}


def t_find_supplier(relay, s, a: HandleIn, call):
    h = _handle(relay, s, a.evidence_handle, "fact:alias:")
    vendor = h["value"].get("vendor_id")
    row = relay.sandbox.supplier_for_vendor(s["case_id"], vendor)
    call["evidence"] = [{"node": h["node"], "version": h["node_revision"], "field": "vendor_id", "dependency": "OBSERVED_READ"}]
    return {"vendor_id": vendor, "registered": row is not None,
            "suppliers": [{"supplier_id": row["supplier_id"], "vendor_id": row["vendor_id"], "terms": row["terms"],
                           "purchase_approved": bool(row["purchase_approved"]), "version": row["version"]}] if row else [],
            "note": "Read-only destination lookup by the vendor ID in your evidence handle."}


def t_ensure_supplier(relay, s, a: EnsureSupplier, call):
    _handle(relay, s, a.evidence_handle, "fact:alias:")
    return _propose(relay, s, call, "ensure_supplier", {"terms": a.payment_terms}, [a.evidence_handle],
                    "ENSURE_FROM_MAPPING_VIA_MCP")


def t_supplier_details(relay, s, a: SupplierDetails, call):
    task = _task(relay, s)
    d = relay.read_decision(_need_run(s), task.supplier_request or "")
    if d is None:
        raise NotFound("the supplier decision this order depends on does not exist yet", code="AWAITING_PARENT")
    v = d["value"]
    o = v.get("outcome") or {}
    sid = o.get("supplier_id") or ((v.get("effect") or {}).get("observed") or {}).get("supplier_id")
    if a.supplier_reference and a.supplier_reference != sid:
        raise Invalid(f"handed-over reference {a.supplier_reference} does not match the recorded supplier {sid}",
                      code="REFERENCE_MISMATCH")
    call["evidence"] = [{"node": d["node"], "version": 0, "field": "outcome", "dependency": "OBSERVED_READ"}]
    call["parents"] = [v["decision_id"]]
    return {"supplier_id": sid, "vendor_id": o.get("vendor_id"), "sourcing_decision": v["decision_id"],
            "sourcing_disposition": v["disposition"], "supplier_handle": d["handle"]}


def t_eligibility(relay, s, a: Eligibility, call):
    task = _task(relay, s)
    sup = _handle(relay, s, a.supplier_handle, "dec:")
    pol = relay.read_fact(_need_run(s), f"policy:{task.policy}")
    vendor = (sup["value"].get("outcome") or {}).get("vendor_id")
    approved = pol["value"].get("approved_vendors") or []
    call["evidence"] = [{"node": pol["node"], "version": pol["revision"], "field": "approved_vendors", "dependency": "OBSERVED_READ"}]
    return {"vendor_id": vendor, "eligible": vendor in approved, "policy": f"policy:{task.policy}",
            "policy_version": pol["value"].get("version"), "policy_handle": pol["handle"],
            "note": "Advisory. The dispatcher re-checks eligibility with the recorded rule when you create the order."}


def t_create_po(relay, s, a: CreatePO, call):
    _handle(relay, s, a.supplier_handle, "dec:")
    _handle(relay, s, a.policy_handle, "fact:policy:")
    return _propose(relay, s, call, "draft_po", {"po_id": a.po_id, "amount_paise": a.amount_inr * 100},
                    [a.policy_handle, a.supplier_handle], "DRAFT_FROM_HANDED_OVER_SUPPLIER")


def t_get_po(relay, s, a: GetPO, call):
    row = relay.sandbox.read(s["case_id"], f"order:{a.po_id}")
    out: dict[str, Any] = {"po_id": a.po_id, "exists": row is not None}
    if row:
        out.update(status=row["status"], vendor_id=row["vendor_id"], supplier_id=row["supplier_id"],
                   amount=rupees(row["amount_paise"]), amount_paise=row["amount_paise"], version=row["version"])
    task = _task(relay, s) if s["request_id"] else None
    if task and task.order_request:
        d = relay.read_decision(_need_run(s), task.order_request)
        if d and (d["value"].get("outcome") or {}).get("po_id") == a.po_id:
            out["order_handle"] = d["handle"]
            out["order_decision"] = d["value"]["decision_id"]
            call["parents"] = [d["value"]["decision_id"]]
            call["evidence"] = [{"node": d["node"], "version": 0, "field": "outcome", "dependency": "OBSERVED_READ"}]
    return out


def t_notice(relay, s, a: Notice, call):
    _handle(relay, s, a.order_handle, "dec:")
    return _propose(relay, s, call, "simulate_notice", {"notice_id": a.notice_id}, [a.order_handle],
                    "NOTIFY_INTERNAL_SIMULATED")


def t_budget(relay, s, a, call):
    b = relay.read_budget(_need_run(s))
    call["evidence"] = [{"node": b["node"], "version": b["revision"], "field": "available_paise", "dependency": "OBSERVED_READ"}]
    return {"available": rupees(b["value"]["available_paise"]), "available_paise": b["value"]["available_paise"],
            "budget_handle": b["handle"], "destination_revision": b["revision"]}


def t_reserve(relay, s, a: Reserve, call):
    _handle(relay, s, a.order_handle, "dec:")
    _handle(relay, s, a.budget_handle, "obs:budget")
    return _propose(relay, s, call, "reserve", {"hold_id": a.hold_id}, [a.budget_handle, a.order_handle],
                    "RESERVE_FOR_HANDED_OVER_ORDER")


def t_get_hold(relay, s, a: GetHold, call):
    row = relay.sandbox.read(s["case_id"], f"hold:{a.hold_id}")
    return {"hold_id": a.hold_id, "exists": row is not None,
            **({"status": row["status"], "po_id": row["po_id"], "amount": rupees(row["amount_paise"]),
                "amount_paise": row["amount_paise"], "version": row["version"]} if row else {})}


def t_fin_summary(relay, s, a, call):
    snap = relay.sandbox.snapshot(s["case_id"])
    return {"opening": rupees(snap["opening_paise"]), "available": rupees(snap["available_paise"]),
            "available_paise": snap["available_paise"],
            "holds": [{k: h[k] for k in ("hold_id", "po_id", "amount_paise", "status", "version")} for h in snap["holds"]],
            "orders": [{k: o[k] for k in ("po_id", "vendor_id", "amount_paise", "status", "version")} for o in snap["orders"]]}


def t_status(relay, s, a, call):
    return execution_status(relay, s["case_id"])


def execution_status(relay: Relay, case_id: str) -> dict[str, Any]:
    j = relay.journal
    cl = A.calls(relay, case_id)
    latest = scanner.latest_scan(j, case_id)
    return {"case_id": case_id,
            "agents": [{k: x[k] for k in ("agent_id", "agent_role", "request_id", "status", "run_id")} for x in A.sessions(relay, case_id)],
            "goals": [{"request_id": g["request_id"], "status": g["status"], "actor": g["actor"]} for g in j.goals(case_id)],
            "tool_calls": len(cl), "failed_tool_calls": sum(1 for c in cl if c["status"] == "FAILED"),
            "decisions": len([d for d in j.decisions(case_id) if d["mode"] != "repair"]),
            "latest_verification": {"complete": latest["complete"], "counts": latest["counts"]} if latest else None}


def t_history(relay, s, a: History, call):
    out = []
    goals = {g["goal_id"]: g for g in relay.journal.goals(s["case_id"])}
    for d in relay.journal.decisions(s["case_id"]):
        rid = goals.get(d["goal_id"], {}).get("request_id")
        if a.request_id and rid != a.request_id:
            continue
        out.append({"decision_id": d["decision_id"], "seq": d["seq"], "request_id": rid, "role": d["role"],
                    "verb": d["verb"], "disposition": d["disposition"], "reason": d["reason"], "status": d["status"],
                    "mode": d["mode"], "tool_call_id": d["tool_call_id"], "outcome": d["outcome"],
                    "evidence": [{"node": v["node"], "version": v["revision"], "field": v["field"]}
                                 for v in ((d["inputs"] or {}).get("sources") or {}).values()]})
    return {"decisions": out}


def t_evidence(relay, s, a: EvidenceQ, call):
    if a.evidence_id:
        d = tt.evidence_detail(relay, s["case_id"], a.evidence_id)
        d.pop("external", None)
        return d
    return {"evidence": tt.evidence_list(relay, s["case_id"])}


def t_graph(relay, s, a: SimRef, call):
    g = tt.graph(relay, s["case_id"], a.simulation_id)
    return {"nodes": [{k: n.get(k) for k in ("id", "type", "label", "status")} for n in g["nodes"]],
            "edges": [{k: e[k] for k in ("source", "target", "relationship", "confidence")} for e in g["edges"]]}


def t_verify(relay, s, a, call):
    return verify_outcome(relay, s["case_id"], by=s["agent_id"])


def verify_outcome(relay: Relay, case_id: str, by: str = "operator") -> dict[str, Any]:
    """Independent verification: approved register vs a fresh destination snapshot. Receipts only explain."""
    A.emit(relay, case_id, "VERIFICATION_STARTED", {"by": by, "sources": ["approved register", "destination snapshot",
                                                                         "decision receipts (explanation only)"]})
    sc = scanner.run_scan(relay.journal, relay.sandbox, case_id, trigger="verify")
    reg = {r["request_id"]: r for r in register.requests(relay.journal, case_id)}
    for f in sc["findings"]:
        if f["status"] != "VERIFIED":
            A.emit(relay, case_id, "DISCREPANCY_DETECTED", {
                "finding_id": f["finding_id"], "request_id": f["request_id"], "status": f["status"], "reason": f["reason"],
                "expected_vendor": f["expected"]["vendor_id"], "legal_name": reg.get(f["request_id"], {}).get("legal_name"),
                "decision_id": f["decision_id"], "cause": f["cause_status"],
                "summary": (f["explanation"] or {}).get("summary") or "Cause unknown."})
    A.emit(relay, case_id, "VERIFICATION_COMPLETED", {"scan_id": sc["scan_id"], "complete": sc["complete"],
                                                     "counts": sc["counts"],
                                                     "statuses": {f["request_id"]: f["status"] for f in sc["findings"]}})
    return {"scan_id": sc["scan_id"], "complete": sc["complete"], "counts": sc["counts"],
            "findings": [{"request_id": f["request_id"], "status": f["status"], "reason": f["reason"],
                          "expected": f["expected"], "observed": f["observed"], "decision_id": f["decision_id"],
                          "cause": f["cause_status"], "summary": (f["explanation"] or {}).get("summary")}
                         for f in sc["findings"]]}


def t_discrepancies(relay, s, a: SimRef, call):
    return tt.discover(relay, s["case_id"], a.simulation_id)


def t_simulate(relay, s, a: SimulateCorrection, call):
    sim = tt.simulate(relay, s["case_id"], a.fact_key, a.proposed, a.change_type, a.reason, a.source_ref)
    return {"simulation_id": sim["simulation_id"], "read_only": True, "impact": sim["impact"],
            "note": "Read-only. Confirming the correction and approving recovery happen on the operator control plane."}


def t_impact(relay, s, a: SimRef, call):
    if not a.simulation_id:
        raise Invalid("simulation_id is required")
    d = tt.diff(relay, s["case_id"], a.simulation_id)
    return {"impact": d["impact"], "summary": d["summary"],
            "rows": [{k: r[k] for k in ("request_id", "agent", "operation", "change", "confidence", "changed_fields")}
                     for r in d["rows"]]}


def t_preview_recovery(relay, s, a: SimRef, call):
    if not a.simulation_id:
        raise Invalid("simulation_id is required")
    sim = tt.simulation(relay, s["case_id"], a.simulation_id)
    if not sim["plan_id"]:
        return {"plan": None, "note": "No plan yet. An operator must confirm the correction first; agents cannot."}
    rv = tt.recovery_view(relay, s["case_id"], sim["plan_id"])
    return {"plan_id": rv["plan_id"], "state": rv["state"],
            "operations": [{k: o[k] for k in ("classification", "target", "why", "depends_on", "risk", "state")}
                           for o in rv["operations"]],
            "note": "Approval and execution are operator-only and are not available over MCP."}


TOOLS: dict[str, tuple[type[BaseModel], str, Callable, dict]] = {
    "list_assigned_tasks": (NoArgs, "List the business requests assigned to this case and the approved requests (read-only).", t_list_tasks, {"readOnlyHint": True}),
    "get_execution_status": (NoArgs, "Agents, goals, tool-call counts and the latest independent verification for this case.", t_status, {"readOnlyHint": True}),
    "search_company": (SearchCompany, "Identify a company by public name, domain or Crustdata ID. Returns candidates with confidence and an evidence reference. Simulated (fictional) unless live=true and the server has a key.", t_search_company, {"readOnlyHint": True, "openWorldHint": True}),
    "read_supplier_mapping": (ReadMapping, "Resolve an operational supplier alias to an internal vendor ID. Returns the mapping revision and an evidence handle to pass to later tools.", t_read_mapping, {"readOnlyHint": True}),
    "find_existing_supplier": (HandleIn, "Look up supplier records in the supplier registry for the vendor ID in an evidence handle (read-only).", t_find_supplier, {"readOnlyHint": True}),
    "ensure_supplier": (EnsureSupplier, "Ensure a supplier exists for your assigned request. The backend decides whether to create or reuse and records a decision either way.", t_ensure_supplier, {"readOnlyHint": False, "idempotentHint": True}),
    "get_supplier_details": (SupplierDetails, "Read the sourcing decision your order depends on; returns the supplier reference and a handle.", t_supplier_details, {"readOnlyHint": True}),
    "get_purchase_eligibility": (Eligibility, "Check the purchase policy for the handed-over supplier; returns a policy handle.", t_eligibility, {"readOnlyHint": True}),
    "create_purchase_order": (CreatePO, "Create the assigned purchase order draft in the sandbox procurement system. Policy is enforced by the backend.", t_create_po, {"readOnlyHint": False, "idempotentHint": True}),
    "get_purchase_order": (GetPO, "Read a purchase order from the procurement system; returns an order handle when it is the order your task depends on.", t_get_po, {"readOnlyHint": True}),
    "simulate_internal_notification": (Notice, "Send the assigned internal purchasing notification (sandbox only, never leaves this machine).", t_notice, {"readOnlyHint": False}),
    "get_available_budget": (NoArgs, "Read available budget from the financial ledger; returns a budget handle.", t_budget, {"readOnlyHint": True}),
    "reserve_budget": (Reserve, "Reserve budget for the assigned order. The backend checks the order and the funds.", t_reserve, {"readOnlyHint": False, "idempotentHint": True}),
    "get_reservation": (GetHold, "Read a budget reservation from the financial ledger.", t_get_hold, {"readOnlyHint": True}),
    "get_financial_summary": (NoArgs, "Opening and available budget, holds and orders (read-only).", t_fin_summary, {"readOnlyHint": True}),
    "get_decision_history": (History, "Recorded decision receipts for this case, with the evidence versions they consumed.", t_history, {"readOnlyHint": True}),
    "get_recorded_evidence": (EvidenceQ, "Versioned evidence registry: list, or one record with its versions and consumers.", t_evidence, {"readOnlyHint": True}),
    "get_dependency_graph": (SimRef, "Typed decision dependency graph (optionally coloured by a simulation).", t_graph, {"readOnlyHint": True}),
    "verify_business_outcome": (NoArgs, "Run independent verification: approved register vs destination. VERIFIED / MISSING / CONFLICT / UNKNOWN.", t_verify, {"readOnlyHint": True}),
    "get_discrepancies": (SimRef, "Three-source discovery of missing, incorrect, unexpected and unverified actions.", t_discrepancies, {"readOnlyHint": True}),
    "simulate_evidence_correction": (SimulateCorrection, "Read-only counterfactual: what would have happened with corrected evidence. Never commits or writes.", t_simulate, {"readOnlyHint": True}),
    "get_impact_analysis": (SimRef, "Impact report and execution diff for a simulation.", t_impact, {"readOnlyHint": True}),
    "preview_recovery": (SimRef, "Show the recovery plan for a confirmed correction. Approval and execution stay operator-only.", t_preview_recovery, {"readOnlyHint": True}),
}
assert all(t in TOOLS for ts in A.ROLE_TOOLS.values() for t in ts), "every allowlisted tool must be implemented"


def tool_defs(names: list[str]) -> list[T.Tool]:
    out = []
    for n in names:
        model, desc, _, ann = TOOLS[n]
        schema = model.model_json_schema()
        schema.setdefault("properties", {})
        schema.pop("title", None)
        out.append(T.Tool(name=n, description=desc, input_schema=schema,
                          annotations=T.ToolAnnotations(**ann)))
    return out


# ====================================================================== execution + recording
def _summary(result: Any) -> Any:
    text = canonical(result)
    return result if len(text) <= MAX_RESULT else {"truncated": True, "preview": text[:MAX_RESULT]}


def execute(relay: Relay, token: Optional[str], mcp_session_id: Optional[str], name: str,
            arguments: dict[str, Any]) -> dict[str, Any]:
    """Authenticate, authorize, validate, run through the dispatcher, record, emit. Returns
    {"ok": bool, "result"|"error": ..., "call_id": ...}."""
    s = A.resolve(relay, token)
    A.note_transport_session(relay, s, mcp_session_id)
    cid = s["case_id"]
    call = {"call_id": new_id("mcp"), "decision_id": None, "write": False, "resource": None, "resource_version": None,
            "parents": [], "evidence": [], "decision": None}
    t0 = time.time()
    with relay.journal.connect() as c:
        retry = c.execute("SELECT COUNT(*) FROM mcp_calls WHERE session_id=? AND tool=? AND arguments=?",
                          (s["session_id"], name, canonical(arguments))).fetchone()[0] > 0
    base = {"call_id": call["call_id"], "session_id": s["session_id"], "agent_id": s["agent_id"], "role": s["agent_role"],
            "run_id": s["run_id"], "request_id": s["request_id"], "tool": name}
    A.emit(relay, cid, "TOOL_REQUESTED", base | {"arguments": arguments})
    status, error, result = "OK", None, None
    try:
        if name not in TOOLS:
            raise Denied(f"no such tool {name}", code="UNKNOWN_TOOL")
        if name not in s["allowed_tools"]:
            raise Denied(f"{s['agent_role']} may not call {name}", code="TOOL_NOT_PERMITTED")
        model, _, fn, _ = TOOLS[name]
        try:
            args = model(**(arguments or {}))
        except ValidationError as e:
            raise Invalid("invalid arguments: " + "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()),
                          code="INVALID_ARGUMENTS")
        A.emit(relay, cid, "TOOL_AUTHORIZED", base | {"allowed_by": f"{s['agent_role']} allowlist"})
        result = fn(relay, s, args, call)
    except RelayError as e:
        status, error = "FAILED", {"code": e.code, "message": str(e), "retryable": e.retryable}
    except Exception as e:      # visible, never a fake success
        status, error = "FAILED", {"code": "INTERNAL", "message": f"{type(e).__name__}: {str(e)[:200]}", "retryable": False}
    ms = round((time.time() - t0) * 1000, 1)
    with relay.journal.tx() as c:
        c.execute("INSERT INTO mcp_calls VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (call["call_id"], cid, s["session_id"], (mcp_session_id or "")[:12], s["run_id"], s["agent_id"],
                   s["agent_role"], s["goal_id"], s["request_id"], name, canonical(arguments or {}), status,
                   canonical(error) if error else None, canonical(_summary(result)) if result is not None else None,
                   call["decision_id"], canonical(call["parents"]), canonical(call["evidence"]), call["resource"],
                   call["resource_version"], int(call["write"]), int(retry), t0, ms))
    if status == "FAILED":
        A.emit(relay, cid, "TOOL_FAILED", base | {"error": error, "duration_ms": ms})
        return {"ok": False, "error": error, "call_id": call["call_id"]}
    if call["evidence"]:
        A.emit(relay, cid, "EVIDENCE_CONSUMED", base | {"evidence": call["evidence"]})
    if call["decision"]:
        d = call["decision"]
        A.emit(relay, cid, "DECISION_RECORDED", base | {"decision_id": d["decision_id"], "disposition": d["disposition"],
                                                        "reason": d["reason_code"], "parents": call["parents"],
                                                        "policy_version": d["policy_version"]})
        if not d["write_performed"]:
            A.emit(relay, cid, "ACTION_SUPPRESSED", base | {"decision_id": d["decision_id"], "disposition": d["disposition"],
                                                            "reason": d["reason_code"], "reused_resource": d["reused_resource"]})
        else:
            A.emit(relay, cid, "RESOURCE_CHANGED", base | {"decision_id": d["decision_id"], "resource": d["resource"],
                                                           "version": d["resource_version"], "state": d["verified_state"],
                                                           "available_paise": relay.sandbox.available(cid)})
    A.emit(relay, cid, "TOOL_EXECUTED", base | {"duration_ms": ms, "decision_id": call["decision_id"],
                                                "write_performed": call["write"], "resource": call["resource"],
                                                "retry": retry, "result": _brief(name, result)})
    return {"ok": True, "result": result, "call_id": call["call_id"], "duration_ms": ms}


def _brief(name: str, r: Any) -> Any:
    """Small, sanitized result summary for the event stream."""
    if not isinstance(r, dict):
        return None
    keep = ("vendor_id", "mapping_revision", "registered", "supplier_id", "disposition", "reason_code", "resource",
            "write_performed", "eligible", "po_id", "status", "amount", "available", "hold_id", "exists", "source",
            "status", "reused_resource", "verified_state")
    out = {k: r[k] for k in keep if k in r}
    if name == "search_company":
        out["candidates"] = len(r.get("candidates", []))
    if name == "find_existing_supplier":
        out["suppliers"] = [x["supplier_id"] for x in r.get("suppliers", [])]
    return out


# ====================================================================== server wiring
def _token_from(ctx) -> tuple[Optional[str], Optional[str]]:
    req = ctx.request
    if req is None or not hasattr(req, "headers"):           # stdio
        return os.environ.get("RELAY_AGENT_TOKEN"), "stdio"
    auth = req.headers.get("authorization") or ""
    return (auth[7:].strip() if auth.lower().startswith("bearer ") else None), req.headers.get("mcp-session-id")


def build_server(relay: Relay) -> Server:
    A.ensure_schema(relay)
    tt.ensure_schema(relay)

    async def on_list_tools(ctx, params):
        token, msid = _token_from(ctx)

        def work():
            s = A.resolve(relay, token)
            A.note_transport_session(relay, s, msid)
            A.emit(relay, s["case_id"], "TOOLS_DISCOVERED", {"session_id": s["session_id"], "agent_id": s["agent_id"],
                                                             "role": s["agent_role"], "run_id": s["run_id"],
                                                             "tools": s["allowed_tools"]})
            return tool_defs(s["allowed_tools"])
        try:
            tools = await anyio.to_thread.run_sync(work)
        except RelayError as e:
            raise PermissionError(f"{e.code}: {e}") from None
        return T.ListToolsResult(tools=tools)

    async def on_call_tool(ctx, params):
        token, msid = _token_from(ctx)
        try:
            out = await anyio.to_thread.run_sync(lambda: execute(relay, token, msid, params.name, params.arguments or {}))
        except RelayError as e:
            out = {"ok": False, "error": {"code": e.code, "message": str(e), "retryable": e.retryable}, "call_id": None}
        if not out["ok"]:
            return T.CallToolResult(content=[T.TextContent(type="text", text=f"{out['error']['code']}: {out['error']['message']}")],
                                    structured_content={"error": out["error"], "call_id": out["call_id"]}, is_error=True)
        body = {"call_id": out["call_id"], "duration_ms": out["duration_ms"], **out["result"]}
        return T.CallToolResult(content=[T.TextContent(type="text", text=canonical(body)[:4000])], structured_content=body)

    return Server("relay", version="1.0", title="Relay",
                  instructions="Relay sandbox business tools. Every call is authorized for your assigned role and "
                               "request, recorded as evidence or a decision receipt, and independently verified.",
                  on_list_tools=on_list_tools, on_call_tool=on_call_tool)


def build_app(relay: Relay, host: str = "127.0.0.1"):
    """Streamable HTTP ASGI app with DNS-rebinding protection: localhost Host and Origin only."""
    from mcp.server.transport_security import TransportSecuritySettings
    sec = TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                    allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"],
                                    allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"])
    return build_server(relay).streamable_http_app(streamable_http_path="/mcp", transport_security=sec, host=host)


def main() -> None:
    import argparse
    from pathlib import Path
    p = argparse.ArgumentParser()
    p.add_argument("--stdio", action="store_true")
    p.add_argument("--port", type=int, default=int(os.environ.get("RELAY_MCP_PORT", 8400)))
    a = p.parse_args()
    data = Path(os.environ.get("RELAY_DATA_DIR", Path(__file__).parent / "data"))
    data.mkdir(parents=True, exist_ok=True)
    relay = Relay(str(data / "relay.db"), str(data / "dest.db"))
    if a.stdio:
        from mcp.server.stdio import stdio_server
        srv = build_server(relay)

        async def run():
            async with stdio_server() as (r, w):
                await srv.run(r, w, srv.create_initialization_options())
        anyio.run(run)
    else:
        import uvicorn
        uvicorn.run(build_app(relay), host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
