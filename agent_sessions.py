"""Trusted agent sessions for MCP clients, and the MCP call record.

The operator control plane (this module, called from the local API or the studio orchestrator)
issues one short-lived credential per agent per assigned business request. Everything that matters
is bound here, server-side: workspace, case, run, agent, role, goal, parent run and allowed tools.
An MCP client presents only the bearer token; it can never name its own role, case or permissions.
Only a SHA-256 of the token is stored, and no event or record ever contains it.
"""
from __future__ import annotations

import hashlib
import secrets
import time
from typing import Any, Optional

from contracts import Denied, Invalid, Mode, NotFound, Role, canonical
from journal import loads, new_id
from tools import Relay

WORKSPACE = "local"
TTL_SECONDS = 30 * 60

ROLE_MAP: dict[str, Optional[Role]] = {"ORCHESTRATOR": None, "SOURCING_AGENT": Role.SOURCING,
                                       "PROCUREMENT_AGENT": Role.PURCHASING, "FINANCE_AGENT": Role.FINANCE,
                                       "RELAY_REVIEWER": None}

# Explicit allowlists. Recovery approval and execution are not MCP tools at all: they stay on the
# operator control plane. Nothing here can edit the approved register or grant access.
ROLE_TOOLS: dict[str, list[str]] = {
    "ORCHESTRATOR": ["list_assigned_tasks", "get_execution_status"],
    "SOURCING_AGENT": ["search_company", "read_supplier_mapping", "find_existing_supplier", "ensure_supplier"],
    "PROCUREMENT_AGENT": ["get_supplier_details", "get_purchase_eligibility", "create_purchase_order",
                          "get_purchase_order", "simulate_internal_notification"],
    "FINANCE_AGENT": ["get_purchase_order", "get_available_budget", "reserve_budget", "get_reservation",
                      "get_financial_summary"],
    "RELAY_REVIEWER": ["get_execution_status", "get_decision_history", "get_recorded_evidence",
                       "get_dependency_graph", "verify_business_outcome", "get_discrepancies",
                       "simulate_evidence_correction", "get_impact_analysis", "preview_recovery",
                       "get_financial_summary"],
}
TASK_ROLE = {"ensure_supplier": "SOURCING_AGENT", "draft_po": "PROCUREMENT_AGENT", "notice": "PROCUREMENT_AGENT",
             "reserve": "FINANCE_AGENT"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_sessions (session_id TEXT PRIMARY KEY, token_hash TEXT UNIQUE, workspace_id TEXT,
  case_id TEXT, run_id TEXT, agent_id TEXT, agent_role TEXT, goal_id TEXT, request_id TEXT, parent_run_id TEXT,
  allowed_tools TEXT, mode TEXT, status TEXT, issued_at REAL, expires_at REAL, ended_at REAL, mcp_session_ids TEXT);
CREATE INDEX IF NOT EXISTS agent_sessions_case ON agent_sessions (case_id);
CREATE TABLE IF NOT EXISTS mcp_calls (call_id TEXT PRIMARY KEY, case_id TEXT, session_id TEXT, mcp_session_id TEXT,
  run_id TEXT, agent_id TEXT, agent_role TEXT, goal_id TEXT, request_id TEXT, tool TEXT, arguments TEXT,
  status TEXT, error TEXT, result TEXT, decision_id TEXT, parent_decisions TEXT, evidence TEXT, resource TEXT,
  resource_version INTEGER, write_performed INTEGER, retry INTEGER, started_at REAL, duration_ms REAL);
CREATE INDEX IF NOT EXISTS mcp_calls_case ON mcp_calls (case_id, started_at);
"""


def ensure_schema(relay: Relay) -> None:
    with relay.journal.connect() as c:
        c.executescript(SCHEMA)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def emit(relay: Relay, case_id: str, kind: str, payload: dict[str, Any]) -> None:
    """Persist one sanitized execution event in the journal (the stream and playback read these)."""
    with relay.journal.tx() as c:
        relay.journal.event(c, case_id, kind, payload)


def issue(relay: Relay, case_id: str, agent_id: str, role: str, request_id: Optional[str] = None,
          mode: str = "reproducible", parent_run_id: Optional[str] = None) -> dict[str, Any]:
    """Operator-only: issue a session for one agent and (for workers) one assigned business request.
    Returns the token once. Workers get a fresh run bound to the request's goal."""
    ensure_schema(relay)
    if role not in ROLE_MAP:
        raise Invalid(f"unknown agent role {role}", code="UNKNOWN_ROLE")
    relay.journal.case(case_id)
    run_id = goal_id = None
    if ROLE_MAP[role] is not None:
        task = next((t for t in relay.tasks(case_id) if t.request_id == request_id), None)
        if task is None:
            raise NotFound(f"no assigned business request {request_id} in this case")
        if TASK_ROLE[task.task] != role:
            raise Denied(f"{request_id} is a {task.task} task; it cannot be assigned to {role}", code="ROLE_MISMATCH")
        if parent_run_id is None:
            from workers import parent_run_for
            parent_run_id = parent_run_for(relay, case_id, task)
        ids = relay.start_run(case_id, task, mode=Mode.MODEL if mode == "live" else Mode.SCRIPTED,
                              parent_run=parent_run_id, prompt_version=f"mcp.{mode}.v1")
        run_id, goal_id = ids["run_id"], ids["goal_id"]
    elif request_id:
        raise Invalid(f"{role} sessions are not bound to a business request", code="NO_GOAL_FOR_ROLE")
    token = "rly_" + secrets.token_urlsafe(24)
    sid = new_id("ses")
    now = time.time()
    with relay.journal.tx() as c:
        c.execute("INSERT INTO agent_sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (sid, _hash(token), WORKSPACE, case_id, run_id, agent_id, role, goal_id, request_id, parent_run_id,
                   canonical(ROLE_TOOLS[role]), mode, "ACTIVE", now, now + TTL_SECONDS, None, canonical([])))
        relay.journal.event(c, case_id, "AGENT_STARTED", {"session_id": sid, "agent_id": agent_id, "role": role,
                                                          "run_id": run_id, "goal_id": goal_id, "request_id": request_id,
                                                          "parent_run_id": parent_run_id, "mode": mode,
                                                          "allowed_tools": ROLE_TOOLS[role]})
    return {"token": token, "session_id": sid, "case_id": case_id, "run_id": run_id, "agent_id": agent_id,
            "role": role, "goal_id": goal_id, "request_id": request_id, "parent_run_id": parent_run_id,
            "allowed_tools": ROLE_TOOLS[role], "expires_at": now + TTL_SECONDS}


def resolve(relay: Relay, token: Optional[str]) -> dict[str, Any]:
    """Token -> bound session. Unknown, expired or ended sessions are refused."""
    ensure_schema(relay)
    if not token:
        raise Denied("missing agent credential", code="UNAUTHENTICATED")
    with relay.journal.connect() as c:
        r = c.execute("SELECT * FROM agent_sessions WHERE token_hash=?", (_hash(token),)).fetchone()
    if not r:
        raise Denied("unknown agent credential", code="UNAUTHENTICATED")
    s = dict(r) | {"allowed_tools": loads(r["allowed_tools"]), "mcp_session_ids": loads(r["mcp_session_ids"]) or []}
    if s["status"] != "ACTIVE":
        raise Denied(f"agent session is {s['status'].lower()}", code="SESSION_ENDED")
    if time.time() > s["expires_at"]:
        raise Denied("agent session expired", code="SESSION_EXPIRED")
    return s


def note_transport_session(relay: Relay, s: dict[str, Any], mcp_session_id: Optional[str]) -> bool:
    """Record the MCP transport session the first time it appears. Returns True if new."""
    if not mcp_session_id or mcp_session_id in s["mcp_session_ids"]:
        return False
    ids = s["mcp_session_ids"] + [mcp_session_id]
    with relay.journal.tx() as c:
        c.execute("UPDATE agent_sessions SET mcp_session_ids=? WHERE session_id=?", (canonical(ids), s["session_id"]))
        relay.journal.event(c, s["case_id"], "MCP_SESSION_CONNECTED", {"session_id": s["session_id"],
                                                                       "agent_id": s["agent_id"], "role": s["agent_role"],
                                                                       "run_id": s["run_id"], "mcp_session": mcp_session_id[:8]})
    s["mcp_session_ids"] = ids
    return True


def complete(relay: Relay, session_id: str, status: str = "DONE", summary: Optional[dict] = None) -> None:
    ensure_schema(relay)
    with relay.journal.connect() as c:
        r = c.execute("SELECT * FROM agent_sessions WHERE session_id=?", (session_id,)).fetchone()
    if not r:
        raise NotFound("unknown agent session")
    if r["run_id"]:
        relay.finish_run(r["run_id"], status)
    with relay.journal.tx() as c:
        c.execute("UPDATE agent_sessions SET status='ENDED', ended_at=? WHERE session_id=?", (time.time(), session_id))
        relay.journal.event(c, r["case_id"], "AGENT_COMPLETED", {"session_id": session_id, "agent_id": r["agent_id"],
                                                                 "role": r["agent_role"], "run_id": r["run_id"],
                                                                 "request_id": r["request_id"], "status": status,
                                                                 **(summary or {})})


def sessions(relay: Relay, case_id: str) -> list[dict[str, Any]]:
    ensure_schema(relay)
    with relay.journal.connect() as c:
        rows = c.execute("SELECT * FROM agent_sessions WHERE case_id=? ORDER BY issued_at", (case_id,)).fetchall()
    return [{k: r[k] for k in r.keys() if k != "token_hash"} | {"allowed_tools": loads(r["allowed_tools"]),
                                                               "mcp_session_ids": loads(r["mcp_session_ids"])}
            for r in rows]


def calls(relay: Relay, case_id: str, after: float = 0) -> list[dict[str, Any]]:
    ensure_schema(relay)
    with relay.journal.connect() as c:
        rows = c.execute("SELECT * FROM mcp_calls WHERE case_id=? AND started_at>? ORDER BY started_at",
                         (case_id, after)).fetchall()
    return [dict(r) | {"arguments": loads(r["arguments"]), "result": loads(r["result"]),
                       "evidence": loads(r["evidence"]), "parent_decisions": loads(r["parent_decisions"]),
                       "write_performed": bool(r["write_performed"])} for r in rows]
