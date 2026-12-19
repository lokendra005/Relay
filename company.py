"""Meridian Industries: an autonomous procurement company whose agents work only through Relay's MCP server.

    Atlas  (ORCHESTRATOR)      reads assigned requests over MCP, delegates, passes references, tracks completion
    Scout  (SOURCING_AGENT)    resolves identities, searches public evidence, ensures suppliers
    Forge  (PROCUREMENT_AGENT) checks eligibility, drafts orders, sends the internal notice
    Ledger (FINANCE_AGENT)     verifies the order, reads funds, reserves budget (deterministic policy in every mode)

Every agent gets its own server-issued credential for one assigned request and its own MCP client session over
Streamable HTTP. Agents never import business functions or touch the databases: they discover tools and call
them through MCP. The orchestration process issues sessions on the operator control plane, which is the only
place a credential is created.

Modes, never switched silently:
  reproducible  deterministic workers making real MCP calls against the stale operational mapping
  live          Scout and Forge choose tools with a model (bounded turns, timeouts); Ledger stays deterministic
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import traceback
from contextlib import asynccontextmanager
from typing import Any, Awaitable, Callable, Optional

import agent_sessions as A
from contracts import Invalid, RelayError, canonical, w1_scenario
from tools import Relay

COMPANY = "Meridian Industries"
DEFAULT_INSTRUCTION = ("Onboard Aster Tools and Aster Services. Prepare a ₹45,000 purchase order for Aster Services "
                       "and a separate ₹5,000 draft for Aster Tools. Reserve the budget for the Services order and "
                       "notify the internal purchasing team.")
AGENTS = {"ORCHESTRATOR": ("atlas", "Atlas", "Operations Coordinator"),
          "SOURCING_AGENT": ("scout", "Scout", "Supplier Intelligence Agent"),
          "PROCUREMENT_AGENT": ("forge", "Forge", "Purchasing Agent"),
          "FINANCE_AGENT": ("ledger", "Ledger", "Financial Operations Agent")}
MAX_TURNS = 8
TURN_TIMEOUT = 45.0
MCP_URL = os.environ.get("RELAY_MCP_URL", "http://127.0.0.1:8400/mcp")


def model_status() -> tuple[bool, str]:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return False, "ANTHROPIC_API_KEY is not set on the server"
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False, "the anthropic package is not installed"
    return True, os.environ.get("RELAY_MODEL", "claude-sonnet-5-5")


# ====================================================================== MCP client
@asynccontextmanager
async def mcp_session(url: str, token: str):
    """One genuine MCP client session: Streamable HTTP, initialize, then tools/list and tools/call."""
    from mcp.client.session import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client
    http = create_mcp_http_client(headers={"Authorization": f"Bearer {token}"})
    async with http:
        async with streamable_http_client(url, http_client=http) as streams:
            async with ClientSession(streams[0], streams[1]) as s:
                await s.initialize()
                yield s


class Agent:
    """An agent's MCP handle: discovered tools and a call() that returns (ok, structured result)."""

    def __init__(self, session, tools):
        self.session, self.tools = session, tools
        self.failed = 0
        self.calls = 0

    async def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls += 1
        r = await self.session.call_tool(name, args)
        body = r.structured_content or {}
        if r.is_error:
            self.failed += 1
            raise ToolError(name, body.get("error") or {"code": "ERROR", "message": "tool failed"})
        return body


class ToolError(Exception):
    def __init__(self, tool: str, error: dict):
        super().__init__(f"{tool}: {error.get('code')}: {error.get('message')}")
        self.tool, self.error = tool, error


# ====================================================================== reproducible workers
async def scout(agent: Agent, task: dict, refs: dict) -> dict:
    m = await agent.call("read_supplier_mapping", {"supplier_alias": task["alias"]})
    await agent.call("search_company", {"company_name": m["display"]})            # public evidence, advisory
    await agent.call("find_existing_supplier", {"evidence_handle": m["evidence_handle"]})
    d = await agent.call("ensure_supplier", {"evidence_handle": m["evidence_handle"], "payment_terms": task["terms"]})
    sup = (d.get("verified_state") or {}).get("supplier_id") or (d.get("resource") or d.get("reused_resource") or "").split(":")[-1]
    return {"supplier_id": sup, "vendor_id": m["vendor_id"], "decision_id": d["decision_id"],
            "summary": f"{'Registered' if d['write_performed'] else 'Reused'} supplier {sup} ({m['vendor_id']})"}


async def forge_order(agent: Agent, task: dict, refs: dict) -> dict:
    sup_ref = refs.get(task["supplier_request"], {}).get("supplier_id")
    s = await agent.call("get_supplier_details", {"supplier_reference": sup_ref} if sup_ref else {})
    e = await agent.call("get_purchase_eligibility", {"supplier_handle": s["supplier_handle"]})
    d = await agent.call("create_purchase_order", {"po_id": task["po_id"], "amount_inr": task["amount_paise"] // 100,
                                                   "supplier_handle": s["supplier_handle"], "policy_handle": e["policy_handle"]})
    return {"po_id": task["po_id"], "decision_id": d["decision_id"], "created": d["write_performed"],
            "summary": f"{task['po_id']} {'created' if d['write_performed'] else 'not created (' + d['reason_code'] + ')'}"}


async def forge_notice(agent: Agent, task: dict, refs: dict) -> dict:
    po = refs.get(task["order_request"], {}).get("po_id")
    o = await agent.call("get_purchase_order", {"po_id": po})
    if "order_handle" not in o:
        raise ToolError("get_purchase_order", {"code": "NO_ORDER", "message": f"{po} is not available"})
    d = await agent.call("simulate_internal_notification", {"notice_id": task["notice_id"], "order_handle": o["order_handle"]})
    return {"notice_id": task["notice_id"], "decision_id": d["decision_id"], "summary": f"Notice {task['notice_id']} sent (sandbox)"}


async def ledger(agent: Agent, task: dict, refs: dict) -> dict:
    """Deterministic financial policy in every mode."""
    po = refs.get(task["order_request"], {}).get("po_id")
    o = await agent.call("get_purchase_order", {"po_id": po})
    if not o.get("exists") or "order_handle" not in o:
        raise ToolError("get_purchase_order", {"code": "NO_ORDER", "message": f"{po} is not available"})
    b = await agent.call("get_available_budget", {})
    d = await agent.call("reserve_budget", {"hold_id": task["hold_id"], "order_handle": o["order_handle"],
                                            "budget_handle": b["budget_handle"]})
    h = await agent.call("get_reservation", {"hold_id": task["hold_id"]})
    return {"hold_id": task["hold_id"], "decision_id": d["decision_id"], "amount": h.get("amount"),
            "summary": f"{task['hold_id']} reserved {h.get('amount')}" if d["write_performed"] else f"No reservation ({d['reason_code']})"}


WORKERS: dict[str, Callable[[Agent, dict, dict], Awaitable[dict]]] = {
    "ensure_supplier": scout, "draft_po": forge_order, "notice": forge_notice, "reserve": ledger}


# ====================================================================== live (model-driven) workers
INSTRUCTIONS = {
    "SOURCING_AGENT": ("You are Scout, the supplier intelligence agent of {company}. You can only act through the "
                       "tools provided. Your assigned business request: {request}. Make sure a supplier exists for "
                       "this request using the company's operational data, without creating duplicates. When done, "
                       "reply with one short line naming the supplier reference."),
    "PROCUREMENT_AGENT": ("You are Forge, the purchasing agent of {company}. You can only act through the tools "
                          "provided. Your assigned business request: {request}. References handed to you: {refs}. "
                          "Complete the request; the backend enforces purchasing policy. When done, reply with one "
                          "short line naming the resource you produced or why none was produced."),
}


def _request_text(task: dict) -> str:
    t = task["task"]
    if t == "ensure_supplier":
        return f"ensure a supplier for alias '{task['alias']}' on payment terms {task['terms']} (request {task['request_id']})"
    if t == "draft_po":
        return f"draft purchase order {task['po_id']} for ₹{task['amount_paise'] // 100:,} (request {task['request_id']})"
    if t == "reserve":
        return f"reserve budget for the order you are handed, as hold {task['hold_id']} (request {task['request_id']})"
    if t == "notice":
        return f"send internal notice {task['notice_id']} about the order you are handed (request {task['request_id']})"
    return t


async def live_worker(agent: Agent, task: dict, refs: dict, role: str, client=None, model: Optional[str] = None) -> dict:
    """Bounded model loop. The model proposes tool calls; Relay enforces everything. Only observable tool
    calls and results are recorded; the model's text is not stored as reasoning."""
    if client is None:
        import anthropic
        client = anthropic.AsyncAnthropic()
    model = model or os.environ.get("RELAY_MODEL", "claude-sonnet-5-5")
    tools = [{"name": t.name, "description": t.description or "", "input_schema": t.input_schema} for t in agent.tools]
    relevant = {k: v for k, v in refs.items() if k in (task.get("supplier_request"), task.get("order_request"))}
    system = INSTRUCTIONS[role].format(company=COMPANY, request=_request_text(task), refs=json.dumps(relevant) or "none")
    msgs: list[dict] = [{"role": "user", "content": "Begin your assigned request."}]
    last = {}
    for turn in range(MAX_TURNS):
        resp = await asyncio.wait_for(client.messages.create(model=model, max_tokens=1024, system=system,
                                                             tools=tools, messages=msgs), TURN_TIMEOUT)
        blocks = [b if isinstance(b, dict) else b.model_dump() for b in resp.content]
        msgs.append({"role": "assistant", "content": blocks})
        uses = [b for b in blocks if b.get("type") == "tool_use"]
        if not uses:
            text = " ".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
            return {"summary": text[:160] or "finished", "turns": turn + 1, **last}
        results = []
        for u in uses:
            try:
                r = await agent.call(u["name"], u.get("input") or {})
                if r.get("decision_id"):
                    last = {"decision_id": r["decision_id"]}
                    if r.get("verified_state"):
                        last.update({k: v for k, v in r["verified_state"].items() if k in ("supplier_id", "po_id", "notice_id")})
                    elif r.get("reused_resource"):
                        last["supplier_id"] = r["reused_resource"].split(":")[-1]
                results.append({"type": "tool_result", "tool_use_id": u["id"], "content": canonical(r)[:4000]})
            except ToolError as e:
                results.append({"type": "tool_result", "tool_use_id": u["id"], "is_error": True,
                                "content": canonical(e.error)})
        msgs.append({"role": "user", "content": results})
    return {"summary": f"stopped at the {MAX_TURNS}-turn limit", "turns": MAX_TURNS, "turn_limit": True, **last}


# ====================================================================== orchestration (Atlas)
def new_case(relay: Relay) -> str:
    with relay.journal.tx() as c:
        n = relay.journal.next_seq(c, "meridian")
    return relay.create_case(w1_scenario(), label=COMPANY, case_id=f"MERIDIAN-{n:03d}")


async def run_company(relay: Relay, case_id: str, mode: str, instruction: str, url: Optional[str] = None,
                      model_client=None) -> dict[str, Any]:
    """Atlas runs the company. Every business action below is an MCP tool call by the assigned agent."""
    url = url or MCP_URL
    snap = relay.sandbox.snapshot(case_id)
    A.emit(relay, case_id, "RUN_STARTED", {"company": COMPANY, "mode": mode, "instruction": instruction,
                                           "opening_paise": snap["opening_paise"], "available_paise": snap["available_paise"],
                                           "mcp_url": url, "agents": {r: v[1] for r, v in AGENTS.items()}})
    atlas = A.issue(relay, case_id, "atlas", "ORCHESTRATOR", mode=mode)
    results: dict[str, dict] = {}
    failed = calls = 0
    status = "DONE"
    async with mcp_session(url, atlas["token"]) as s:
        at = Agent(s, (await s.list_tools()).tools)
        plan = await at.call("list_assigned_tasks", {})
        for task in plan["tasks"]:
            role = task["assign_to"]
            agent_id, name, _ = AGENTS[role]
            refs = {k: results[k] for k in (task.get("supplier_request"), task.get("order_request")) if k in results}
            A.emit(relay, case_id, "AGENT_HANDOFF", {"from": "atlas", "to": agent_id, "kind": "delegation",
                                                     "request_id": task["request_id"], "task": task["task"],
                                                     "reference": _request_text(task),
                                                     "carries": [_ref_label(r) for r in refs.values()]})
            ses = A.issue(relay, case_id, agent_id, role, task["request_id"], mode=mode)
            out, st = {}, "DONE"
            try:
                async with mcp_session(url, ses["token"]) as ws:
                    ag = Agent(ws, (await ws.list_tools()).tools)
                    if mode == "live" and role in INSTRUCTIONS:
                        out = await live_worker(ag, task, results, role, client=model_client)
                    else:
                        out = await WORKERS[task["task"]](ag, task, results)
                    failed += ag.failed
                    calls += ag.calls
            except ToolError as e:
                st, out = "STOPPED", {"summary": f"stopped: {e.error.get('code')}"}
                failed += 1
            except Exception as e:
                st, out = "ERROR", {"summary": f"error: {type(e).__name__}"}
                status = "ERROR"
                A.emit(relay, case_id, "RUN_ERROR", {"agent_id": agent_id, "error": f"{type(e).__name__}: {str(e)[:200]}"})
            results[task["request_id"]] = out
            A.complete(relay, ses["session_id"], st, {"summary": out.get("summary"), "result": _ref_label(out)})
            if out and st == "DONE":
                A.emit(relay, case_id, "AGENT_HANDOFF", {"from": agent_id, "to": "atlas", "kind": "result",
                                                         "request_id": task["request_id"], "reference": _ref_label(out),
                                                         "resource": _resource(out)})
                for nxt in _consumers(plan["tasks"]).get(task["request_id"], []):
                    to = AGENTS[nxt["assign_to"]][0]
                    if to != agent_id:
                        A.emit(relay, case_id, "AGENT_HANDOFF", {"from": agent_id, "to": to, "kind": "reference",
                                                                 "request_id": nxt["request_id"],
                                                                 "reference": _ref_label(out), "resource": _resource(out)})
        st_now = await at.call("get_execution_status", {})
    relay.reconcile(case_id)
    with relay.journal.tx() as c:
        c.execute("INSERT OR IGNORE INTO run_requests VALUES (?,?,?)",
                  (case_id, "studio", canonical({"payload": {"mode": f"mcp-{mode}", "skip": []}, "case_id": case_id})))
    summary = {"agents_completed": sum(1 for r in results.values() if r and not str(r.get("summary", "")).startswith(("stopped", "error"))), "failed_tool_calls": st_now["failed_tool_calls"],
               "tool_calls": st_now["tool_calls"], "decisions": st_now["decisions"], "status": status}
    A.complete(relay, atlas["session_id"], status, {"summary": "All operational agents completed" if status == "DONE"
                                                    else "Run ended with an error", **summary})
    A.emit(relay, case_id, "RUN_FINISHED", summary | {"mode": mode})
    return summary


def _consumers(tasks: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for t in tasks:
        for k in (t.get("supplier_request"), t.get("order_request")):
            if k:
                out.setdefault(k, []).append(t)
    return out


def _ref_label(out: dict) -> str:
    if out.get("hold_id"):
        return f"{out['hold_id']} reserved {out.get('amount') or ''}".strip()
    if out.get("po_id"):
        return f"{out['po_id']} {'created' if out.get('created', True) else 'not created'}"
    if out.get("supplier_id"):
        return f"Supplier {out['supplier_id']} resolved"
    if out.get("notice_id"):
        return f"Notice {out['notice_id']} sent"
    return out.get("summary") or "—"


def _resource(out: dict) -> Optional[str]:
    for k, p in (("hold_id", "hold"), ("po_id", "order"), ("supplier_id", "supplier"), ("notice_id", "notice")):
        if out.get(k):
            return f"{p}:{out[k]}"
    return None


_RUNNING: dict[str, threading.Thread] = {}


def start(relay: Relay, mode: str, instruction: str, url: Optional[str] = None) -> dict[str, Any]:
    """Create a fresh case and run the company in a background thread (its own event loop). Returns at once."""
    url = url or MCP_URL
    if mode not in ("reproducible", "live"):
        raise Invalid("mode must be reproducible or live", code="INVALID_MODE")
    if mode == "live":
        ok, why = model_status()
        if not ok:
            raise RelayError(f"live agents unavailable: {why}", code="MODEL_UNAVAILABLE")
    case_id = new_case(relay)

    def go():
        try:
            asyncio.run(run_company(relay, case_id, mode, instruction, url))
        except Exception as e:
            A.emit(relay, case_id, "RUN_ERROR", {"error": f"{type(e).__name__}: {str(e)[:300]}",
                                                 "trace": traceback.format_exc()[-400:]})
            A.emit(relay, case_id, "RUN_FINISHED", {"status": "ERROR", "mode": mode})
    th = threading.Thread(target=go, name=f"company-{case_id}", daemon=True)
    _RUNNING[case_id] = th
    th.start()
    return {"case_id": case_id, "mode": mode, "company": COMPANY, "mcp_url": url}
