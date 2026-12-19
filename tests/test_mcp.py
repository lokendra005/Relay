"""Relay over the real MCP transport: a Streamable HTTP server on a free localhost port, genuine MCP client
sessions, the Meridian Industries company run, and every destination assertion through the read-only Oracle."""
import asyncio
import socket
import threading
import time

import httpx
import pytest
import uvicorn

import agent_sessions as A
import company
import mcp_server
import repair
import timetravel as tt
from contracts import ApproveRequest

REQUIRED = {"MCP_SESSION_CONNECTED", "TOOLS_DISCOVERED", "AGENT_STARTED", "TOOL_REQUESTED", "TOOL_AUTHORIZED",
            "TOOL_EXECUTED", "EVIDENCE_CONSUMED", "DECISION_RECORDED", "ACTION_SUPPRESSED", "RESOURCE_CHANGED",
            "AGENT_HANDOFF", "AGENT_COMPLETED"}


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture
def live(env):
    relay, oracle = env
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(mcp_server.build_app(relay), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield relay, oracle, f"http://127.0.0.1:{port}/mcp"
    srv.should_exit = True
    th.join(timeout=5)


def run(coro):
    return asyncio.run(coro)


async def _tools(url, token):
    async with company.mcp_session(url, token) as s:
        return {t.name for t in (await s.list_tools()).tools}


async def _call(url, token, name, args):
    async with company.mcp_session(url, token) as s:
        r = await s.call_tool(name, args)
        return r.is_error, r.structured_content


def events(relay, cid):
    return relay.journal.events(cid)


# ---------------------------------------------------------------------------------------------------------
def test_per_role_discovery_and_execution_time_authorization(live):
    relay, _, url = live
    cid = company.new_case(relay)
    tokens = {"ORCHESTRATOR": A.issue(relay, cid, "atlas", "ORCHESTRATOR")["token"],
              "SOURCING_AGENT": A.issue(relay, cid, "scout", "SOURCING_AGENT", "G1")["token"],
              "FINANCE_AGENT": A.issue(relay, cid, "ledger", "FINANCE_AGENT", "G4")["token"],
              "PROCUREMENT_AGENT": A.issue(relay, cid, "forge", "PROCUREMENT_AGENT", "G3")["token"],
              "RELAY_REVIEWER": A.issue(relay, cid, "relay", "RELAY_REVIEWER")["token"]}
    for role, tok in tokens.items():
        assert run(_tools(url, tok)) == set(A.ROLE_TOOLS[role])
    # sourcing cannot reserve funds; finance cannot touch supplier identity; procurement cannot reach recovery
    for role, tool, args in (("SOURCING_AGENT", "reserve_budget", {"hold_id": "H7", "order_handle": "h_1", "budget_handle": "h_2"}),
                             ("FINANCE_AGENT", "ensure_supplier", {"evidence_handle": "h_1", "payment_terms": "net30"}),
                             ("FINANCE_AGENT", "read_supplier_mapping", {"supplier_alias": "Services"}),
                             ("PROCUREMENT_AGENT", "preview_recovery", {"simulation_id": "x"}),
                             ("ORCHESTRATOR", "create_purchase_order", {"po_id": "PO-7", "amount_inr": 1, "supplier_handle": "h_1", "policy_handle": "h_2"})):
        err, body = run(_call(url, tokens[role], tool, args))
        assert err and body["error"]["code"] == "TOOL_NOT_PERMITTED", (role, tool)
    # no MCP tool can approve, apply, confirm or issue access, for any role
    for ts in A.ROLE_TOOLS.values():
        assert not {t for t in ts if any(w in t for w in ("approve", "apply", "execute", "confirm", "issue", "grant"))}
    # role/workspace values supplied by an agent are ignored: the binding is server-side
    err, body = run(_call(url, tokens["SOURCING_AGENT"], "read_supplier_mapping",
                          {"supplier_alias": "Tools", "role": "RELAY_REVIEWER", "case_id": "other"}))
    assert not err and body["vendor_id"] == "V01"
    failed = [e for e in events(relay, cid) if e["kind"] == "TOOL_FAILED"]
    assert len(failed) == 5 and all(e["payload"]["error"]["code"] == "TOOL_NOT_PERMITTED" for e in failed)
    # another run's handle is refused even by the right tool
    other = A.issue(relay, cid, "scout", "SOURCING_AGENT", "G2")["token"]
    _, m = run(_call(url, other, "read_supplier_mapping", {"supplier_alias": "Services"}))
    err, body = run(_call(url, tokens["SOURCING_AGENT"], "ensure_supplier", {"evidence_handle": m["evidence_handle"],
                                                                             "payment_terms": "net30"}))
    assert err and body["error"]["code"] == "HANDLE_NOT_BOUND_TO_RUN"


def test_credentials_origin_and_session_lifecycle(live):
    relay, _, url = live
    cid = company.new_case(relay)
    ses = A.issue(relay, cid, "scout", "SOURCING_AGENT", "G1")
    with pytest.raises(Exception):
        run(_tools(url, "rly_bogus"))
    r = httpx.post(url, headers={"Origin": "http://evil.example", "Authorization": f"Bearer {ses['token']}",
                                 "Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
                   json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert r.status_code in (400, 403, 421)
    A.complete(relay, ses["session_id"])
    with pytest.raises(Exception):
        run(_tools(url, ses["token"]))
    with relay.journal.connect() as c:
        assert c.execute("SELECT COUNT(*) FROM agent_sessions WHERE token_hash LIKE 'rly_%'").fetchone()[0] == 0
    assert all("rly_" not in str(e["payload"]) for e in events(relay, cid))     # no credential in any event


def test_company_run_through_mcp_produces_the_business_state(live):
    relay, oracle, url = live
    cid = company.new_case(relay)
    summary = run(company.run_company(relay, cid, "reproducible", company.DEFAULT_INSTRUCTION, url))
    assert summary["status"] == "DONE" and summary["failed_tool_calls"] == 0 and summary["agents_completed"] == 6
    rows = oracle.rows(cid)
    assert [s["vendor_id"] for s in rows["suppliers"]] == ["V01"]
    assert sorted((o["po_id"], o["status"], o["amount_paise"]) for o in rows["orders"]) == [("PO-7", "DRAFT", 4_500_000),
                                                                                         ("PO-8", "DRAFT", 500_000)]
    assert [(h["hold_id"], h["amount_paise"], h["status"]) for h in rows["holds"]] == [("H7", 4_500_000, "ACTIVE")]
    assert rows["available"] == 5_500_000 and len(rows["notices"]) == 1
    # six original business decisions, each tied to the MCP call that produced it
    decs = [d for d in relay.journal.decisions(cid) if d["mode"] != "repair"]
    assert len(decs) == 6
    calls = {c["call_id"]: c for c in A.calls(relay, cid)}
    for d in decs:
        assert d["tool_call_id"] in calls and calls[d["tool_call_id"]]["decision_id"] == d["decision_id"]
    reuse = next(d for d in decs if d["disposition"] == "REUSE")
    rc = calls[reuse["tool_call_id"]]
    assert rc["write_performed"] is False and rc["resource"] == "supplier:S1"
    kinds = {e["kind"] for e in events(relay, cid)}
    assert REQUIRED <= kinds
    sup = [e for e in events(relay, cid) if e["kind"] == "ACTION_SUPPRESSED"]
    assert len(sup) == 1 and sup[0]["payload"]["reason"] == "SAME_VENDOR_SAME_TERMS"
    hand = [e["payload"]["reference"] for e in events(relay, cid) if e["kind"] == "AGENT_HANDOFF" and e["payload"]["kind"] != "delegation"]
    assert "Supplier S1 resolved" in hand and "PO-7 created" in hand and any(h.startswith("H7 reserved") for h in hand)
    seqs = [e["seq"] for e in events(relay, cid)]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)


def test_verification_ignores_mcp_logs_and_recovery_works(live):
    relay, oracle, url = live
    cid = company.new_case(relay)
    run(company.run_company(relay, cid, "reproducible", company.DEFAULT_INSTRUCTION, url))
    v = mcp_server.verify_outcome(relay, cid)
    st = {f["request_id"]: f["status"] for f in v["findings"]}
    assert st == {"G1": "VERIFIED", "G2": "MISSING"}
    disc = [e for e in events(relay, cid) if e["kind"] == "DISCREPANCY_DETECTED"]
    assert len(disc) == 1 and disc[0]["payload"]["expected_vendor"] == "V02" and disc[0]["payload"]["decision_id"]
    before = oracle.rows(cid)
    sim = tt.simulate(relay, cid, "alias:Services", {"vendor_id": "V02"}, "HISTORICAL_CORRECTION", "R1 lists V02", "R1:G2")
    assert oracle.rows(cid) == before and sim["impact"]["affected_decisions"] == 4
    out = tt.confirm(relay, cid, sim["simulation_id"])
    rv = out["recovery"]
    repair.approve(relay, cid, rv["plan_id"], ApproveRequest(digest=rv["digest"], case_rev=rv["case_rev"], reason="reviewed"))
    repair.apply(relay, cid, rv["plan_id"], rv["digest"])
    after = oracle.rows(cid)
    assert after["available"] == 10_000_000 and {s["vendor_id"] for s in after["suppliers"]} == {"V01", "V02"}
    assert next(o for o in after["orders"] if o["po_id"] == "PO-8")["status"] == "DRAFT"
    keys = oracle.q("SELECT COUNT(*) n FROM applied_keys WHERE case_id=?", cid)[0]["n"]
    again = repair.apply(relay, cid, rv["plan_id"], rv["digest"])
    assert again["report"]["replay"]["additional_effects"] == 0
    assert oracle.q("SELECT COUNT(*) n FROM applied_keys WHERE case_id=?", cid)[0]["n"] == keys
    kinds = [e["kind"] for e in events(relay, cid)]
    for k in ("VERIFICATION_STARTED", "DISCREPANCY_DETECTED", "IMPACT_ANALYSIS_STARTED", "REPLAY_COMPLETED",
              "RECOVERY_STEP_VERIFIED"):
        assert k in kinds
    # verification works with no MCP call at all for the missing work (skipped G2 entirely)
    cid2 = company.new_case(relay)
    v2 = mcp_server.verify_outcome(relay, cid2)
    assert {f["request_id"]: f["status"] for f in v2["findings"]} == {"G1": "MISSING", "G2": "MISSING"}
    assert all(f["cause"] == "UNKNOWN" for f in v2["findings"])


def test_event_api_playback_and_dedup(live, tmp_path):
    relay, _, url = live
    from fastapi.testclient import TestClient
    from api import create_app
    c = TestClient(create_app(relay=relay))
    cid = company.new_case(relay)
    run(company.run_company(relay, cid, "reproducible", company.DEFAULT_INSTRUCTION, url))
    all_ev = c.get(f"/cases/{cid}/events?limit=2000").json()
    assert all({"id", "seq", "kind", "at", "case_id", "run_id", "payload"} <= set(e) for e in all_ev)
    mid = all_ev[len(all_ev) // 2]["seq"]
    rest = c.get(f"/cases/{cid}/events?after={mid}&limit=2000").json()
    assert [e["seq"] for e in rest] == [e["seq"] for e in all_ev if e["seq"] > mid]
    calls = c.get(f"/cases/{cid}/mcp-calls").json()
    assert len(calls) >= 20 and all(k in calls[0] for k in ("tool", "agent_role", "duration_ms", "decision_id"))
    assert c.get(f"/cases/{cid}/agent-sessions").json()[0]["agent_id"] == "atlas"
    assert all("token" not in s for s in c.get(f"/cases/{cid}/agent-sessions").json())


class _Block(dict):
    def model_dump(self):
        return dict(self)


class StubModel:
    """Scripted stand-in for the model API: each turn reads the last tool result and proposes the next call.
    It exercises the bounded loop, tool_use/tool_result association and MCP execution without network access."""

    def __init__(self):
        self.messages = self

    async def create(self, model, max_tokens, system, tools, messages):
        import json
        names = {t["name"] for t in tools}
        last = messages[-1]["content"]
        prev = json.loads(last[0]["content"]) if isinstance(last, list) and last and last[0].get("type") == "tool_result" else None
        step = sum(1 for m in messages if m["role"] == "assistant")
        if "read_supplier_mapping" in names:
            alias = "Tools" if "'Tools'" in system else "Services"
            seq = [("read_supplier_mapping", lambda p: {"supplier_alias": alias}),
                   ("ensure_supplier", lambda p: {"evidence_handle": p["evidence_handle"], "payment_terms": "net30"})]
        else:
            seq = []
        if step < len(seq):
            name, mk = seq[step]
            return type("R", (), {"content": [_Block(type="tool_use", id=f"tu_{step}", name=name, input=mk(prev))]})()
        return type("R", (), {"content": [_Block(type="text", text="done")]})()


def test_live_loop_wiring_with_stub_model(live):
    relay, oracle, url = live
    cid = company.new_case(relay)
    ses = A.issue(relay, cid, "scout", "SOURCING_AGENT", "G1", mode="live")
    task = next(t for t in relay.tasks(cid) if t.request_id == "G1").model_dump(mode="json")

    async def go():
        async with company.mcp_session(url, ses["token"]) as s:
            ag = company.Agent(s, (await s.list_tools()).tools)
            return await company.live_worker(ag, task, {}, "SOURCING_AGENT", client=StubModel(), model="stub")
    out = run(go())
    assert out["turns"] == 3 and out.get("supplier_id") == "S1"
    assert [c["tool"] for c in A.calls(relay, cid)] == ["read_supplier_mapping", "ensure_supplier"]
    assert relay.journal.decisions(cid)[0]["mode"] == "model"         # labelled as model-driven, never scripted
    assert oracle.one(cid, "suppliers", "vendor_id", "V01") is not None
