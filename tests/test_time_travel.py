"""Time Travel: versioned evidence, two-stage correction, counterfactual replay, missing-action discovery,
selective recovery. Destination assertions use the independent read-only Oracle, never Relay's flags."""
import time

import httpx
import pytest

import evidence
import repair
import scan
import timetravel as tt
from conftest import ran
from contracts import ApproveRequest, Mode, Stale, w1_scenario
from workers import run_task

SERVICES = "alias:Services"


def simulate(relay, cid, vendor="V02", change_type="HISTORICAL_CORRECTION", effective_from=None, rev=1):
    return tt.simulate(relay, cid, SERVICES, {"vendor_id": vendor}, change_type, "register R1 lists a separate entity",
                       "R1:G2", effective_from=effective_from, expected_revision=rev)


def rows_by_req(relay, cid, sid):
    return {r["request_id"]: r for r in tt._sim_row(relay, cid, sid)["result"]["rows"]}


def confirm_and_approve(relay, cid, sid):
    out = tt.confirm(relay, cid, sid)
    rv = out["recovery"]
    repair.approve(relay, cid, rv["plan_id"], ApproveRequest(digest=rv["digest"], case_rev=rv["case_rev"],
                                                              reason="reviewed the exact steps"))
    return rv


def receipt_fields(relay, cid):
    keep = ("decision_id", "seq", "goal_id", "run_id", "role", "verb", "args", "inputs", "rule_version",
            "disposition", "reason", "outcome", "created_at", "tool_call_id", "evidence")
    return {d["decision_id"]: {k: d[k] for k in keep} for d in relay.journal.decisions(cid)}


# 1 ---------------------------------------------------------------------------------------------
def test_01_one_historical_fact_identifies_affected_decisions(env):
    relay, _ = env
    cid = ran(relay)
    sim = simulate(relay, cid)
    rows = rows_by_req(relay, cid, sim["simulation_id"])
    assert set(rows) == {"G2", "G3", "G4", "G5"}
    assert all(r["assessment"] == "INVALIDATED" for r in rows.values())
    assert rows["G2"]["original"]["outcome"]["disposition"] == "REUSE"
    assert rows["G2"]["alternative"]["outcome"]["disposition"] == "EXECUTE"
    assert rows["G3"]["recomputed_reason"] == "VENDOR_NOT_APPROVED"
    assert rows["G3"]["replay_confidence"] == "POLICY_DERIVED"
    assert [len(rows[g]["witness"]) for g in ("G2", "G3", "G4", "G5")] == [1, 2, 3, 3]
    imp = sim["impact"]
    assert (imp["decisions_examined"], imp["affected_decisions"], imp["unchanged_decisions"]) == (6, 4, 2)
    assert imp["direct"] == 1 and imp["indirect"] == 3


# 2 ---------------------------------------------------------------------------------------------
def test_02_unrelated_decision_unchanged(env):
    relay, _ = env
    cid = ran(relay)
    sim = simulate(relay, cid)
    d = tt.diff(relay, cid, sim["simulation_id"])
    by = {r["request_id"]: r for r in d["rows"]}
    assert by["G1"]["change"] == "UNCHANGED" and by["G6"]["change"] == "UNCHANGED"
    assert by["G6"]["why"] == "no dependency path from the corrected evidence"
    states = {a["decision_id"]: a["assessment"] for a in sim["assessments"]}
    assert states[by["G1"]["decision_id"]] == "VALID" and states[by["G6"]["decision_id"]] == "VALID"


# 3 ---------------------------------------------------------------------------------------------
def test_03_present_day_update_is_not_retroactive(env):
    relay, _ = env
    cid = ran(relay)
    now = simulate(relay, cid, change_type="NEW_INFORMATION")
    assert now["impact"]["affected_decisions"] == 0
    assert now["impact"]["not_applicable"] == 4
    assert tt._sim_row(relay, cid, now["simulation_id"])["result"]["rows"] == []
    # the same fact dated before the run does reach the decisions made after it
    tt.cancel(relay, cid, now["simulation_id"])
    past = simulate(relay, cid, change_type="NEW_INFORMATION", effective_from="2000-01-01T00:00:00Z")
    assert past["impact"]["affected_decisions"] == 4
    tt.cancel(relay, cid, past["simulation_id"])
    # confirming a present-day change appends a version but stales nothing in the past
    now2 = simulate(relay, cid, change_type="NEW_INFORMATION")
    out = tt.confirm(relay, cid, now2["simulation_id"])
    assert out["stale_decisions"] == [] and out["recovery"] is None
    assert all(d["status"] == "CURRENT" for d in relay.journal.decisions(cid))
    vs = tt.versions(relay, cid, SERVICES)
    assert vs[0]["effective_until"] is not None and vs[1]["change_type"] == "NEW_INFORMATION"


# 4 ---------------------------------------------------------------------------------------------
def test_04_simulation_makes_zero_destination_writes(env):
    relay, oracle = env
    cid = ran(relay)
    before = oracle.rows(cid)
    keys = oracle.q("SELECT COUNT(*) n FROM applied_keys WHERE case_id=?", cid)[0]["n"]
    heads = relay.journal.heads(cid)
    sim = simulate(relay, cid)
    tt.graph(relay, cid, sim["simulation_id"])
    tt.diff(relay, cid, sim["simulation_id"])
    tt.discover(relay, cid, sim["simulation_id"])
    assert oracle.rows(cid) == before
    assert oracle.q("SELECT COUNT(*) n FROM applied_keys WHERE case_id=?", cid)[0]["n"] == keys
    assert relay.journal.heads(cid) == heads          # nothing committed to the active registry
    assert sim["impact"]["destination_writes"] == 0 and sim["read_only"]
    tt.cancel(relay, cid, sim["simulation_id"])
    assert relay.journal.heads(cid) == heads and oracle.rows(cid) == before
    with pytest.raises(Exception):
        tt.confirm(relay, cid, sim["simulation_id"])  # a cancelled simulation can never mutate anything


# 5 ---------------------------------------------------------------------------------------------
def test_05_original_evidence_and_receipts_are_immutable(env):
    relay, _ = env
    cid = ran(relay)
    receipts = receipt_fields(relay, cid)
    v1 = relay.journal.fact(cid, SERVICES, 1)
    sim = simulate(relay, cid)
    rv = confirm_and_approve(relay, cid, sim["simulation_id"])
    repair.apply(relay, cid, rv["plan_id"], rv["digest"])
    after = receipt_fields(relay, cid)
    for did, fields in receipts.items():
        assert after[did] == fields                    # recorded decisions are never rewritten
    v1_after = relay.journal.fact(cid, SERVICES, 1)
    assert (v1_after["value"], v1_after["source_ref"], v1_after["observed_at"]) == \
        (v1["value"], v1["source_ref"], v1["observed_at"])
    vs = tt.versions(relay, cid, SERVICES)
    assert [v["value"]["vendor_id"] for v in vs] == ["V01", "V02"] and vs[1]["supersedes_version"] == 1
    # assessments live apart from receipts and do not change when recovery happens
    with relay.journal.connect() as c:
        stored = {r[0]: r[1] for r in c.execute("SELECT decision_id, state FROM assessments WHERE simulation_id=?",
                                                (sim["simulation_id"],))}
    assert set(stored.values()) == {"INVALIDATED"}
    assert "RECOVERED" not in stored.values()
    assert "RECOVERED" in {a["current"] for a in tt.assessments(relay, cid, sim["simulation_id"])}


# 6 ---------------------------------------------------------------------------------------------
def test_06_incorrect_dedup_produces_newly_required_registration(env):
    relay, oracle = env
    cid = ran(relay)
    sim = simulate(relay, cid)
    g2 = rows_by_req(relay, cid, sim["simulation_id"])["G2"]
    assert g2["change_kind"] == "ADDED"
    reused = g2["original"]["effect"]                              # the original run wrote nothing for G2:
    assert reused["own"] is False and reused["resource"] == "supplier:S1"   # it pointed at D1's supplier
    assert relay.journal.decision(reused["reused_from"])["seq"] < g2["seq"]
    assert g2["alternative"]["effect"]["op"] == "create_supplier"
    assert g2["alternative"]["effect"]["payload"]["vendor_id"] == "V02"
    found = tt.discover(relay, cid, sim["simulation_id"])
    miss = [f for f in found["findings"] if f["kind"] == "MISSING_ACTION"]
    assert len(miss) == 1 and miss[0]["resource"] == "vendor:V02"
    assert {"obligation", "destination", "receipts", "counterfactual"} <= set(miss[0]["sources"])
    assert oracle.one(cid, "suppliers", "vendor_id", "V02") is None


# 7 ---------------------------------------------------------------------------------------------
def test_07_missing_obligation_found_without_any_receipt(env):
    relay, oracle = env
    from workers import run_scenario
    cid = relay.create_case(w1_scenario())
    run_scenario(relay, cid, "k1", skip={"G2"})
    assert relay.journal.goal_by_request(cid, "G2") is None      # no goal, no decision, no receipt
    found = tt.discover(relay, cid)
    g2 = next(f for f in found["findings"] if f.get("request_id") == "G2" and f["kind"] == "MISSING_ACTION")
    assert g2["message"] == "Expected operation is missing. The execution cause is unknown."
    assert g2["cause"] == "UNKNOWN_CAUSE" and "decision_id" not in g2
    assert oracle.one(cid, "suppliers", "vendor_id", "V02") is None


# 8 ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("fault", ["timeout", "incomplete"])
def test_08_incomplete_reads_are_unknown_not_missing(env, fault):
    relay, _ = env
    cid = ran(relay)
    relay.sandbox.set_read_fault(cid, fault)
    found = tt.discover(relay, cid)
    assert not found["complete"]
    assert not [f for f in found["findings"] if f["kind"] == "MISSING_ACTION"]
    unknown = [f for f in found["findings"] if f["kind"] == "UNVERIFIED_OUTCOME"]
    assert {f["request_id"] for f in unknown} >= {"G1", "G2"} and all(f["status"] == "UNKNOWN" for f in unknown)


# 9 ---------------------------------------------------------------------------------------------
def test_09_model_dependent_decisions_are_not_deterministic(env):
    relay, _ = env
    cid = relay.create_case(w1_scenario())
    for t in relay.tasks(cid):       # G2 is decided in model mode; the rest are scripted
        run_task(relay, cid, t, Mode.MODEL if t.request_id == "G2" else Mode.SCRIPTED)
    relay.reconcile(cid)
    scan.run_scan(relay.journal, relay.sandbox, cid)
    sim = simulate(relay, cid)
    rows = rows_by_req(relay, cid, sim["simulation_id"])
    assert rows["G2"]["agent"]["mode"] == "model"
    for g in ("G2", "G3", "G4", "G5"):
        assert rows[g]["replay_confidence"] == "MODEL_ESTIMATE"
        assert rows[g]["assessment"] == "REQUIRES_REVIEW"
        assert rows[g]["recovery_eligibility"] == "NOT_ELIGIBLE"
    assert sim["impact"]["affected_decisions"] == 0 and sim["impact"]["uncertain"] == 4
    out = tt.confirm(relay, cid, sim["simulation_id"])
    assert out["recovery"] is None                    # uncertain replay never authorizes recovery


# 10 --------------------------------------------------------------------------------------------
def test_10_sent_notification_is_escalated_not_reversed(env):
    relay, oracle = env
    cid = ran(relay)
    sim = simulate(relay, cid)
    rv = confirm_and_approve(relay, cid, sim["simulation_id"])
    note = next(o for o in rv["operations"] if o["target"].startswith("notice:"))
    assert note["classification"] == "MANUAL_REVIEW" and not note["executable"]
    repair.apply(relay, cid, rv["plan_id"], rv["digest"])
    n = oracle.one(cid, "notices", "notice_id", "N7")
    assert n["status"] == "SENT"
    tasks = oracle.q("SELECT * FROM review_tasks WHERE case_id=? AND notice_id='N7'", cid)
    assert len(tasks) == 1 and tasks[0]["status"] == "OPEN"
    g5 = next(a for a in tt.assessments(relay, cid, sim["simulation_id"]) if a["verb"] == "simulate_notice")
    assert g5["current"] == "REQUIRES_REVIEW"
    out = tt.outcome(relay, cid, rv["plan_id"])
    assert any(e["target"] == "notice:N7" for e in out["exceptions"])


# 11 --------------------------------------------------------------------------------------------
def test_11_change_after_approval_invalidates_the_plan(env):
    relay, oracle = env
    cid = ran(relay)
    sim = simulate(relay, cid)
    rv = confirm_and_approve(relay, cid, sim["simulation_id"])
    relay.sandbox.external_edit(cid, "order:PO-7", status="ISSUED")
    before = oracle.rows(cid)
    with pytest.raises(Stale):
        repair.apply(relay, cid, rv["plan_id"], rv["digest"])
    assert oracle.rows(cid) == before                 # nothing applied
    fresh = tt.refresh_plan(relay, cid, rv["plan_id"])
    assert fresh["plan_id"] != rv["plan_id"] and fresh["state"] == "PREVIEWED"
    assert not any(o["target"] == "order:PO-7" for o in fresh["operations"])
    assert any("ORDER_NOT_DRAFT" in u["why"] for u in fresh["unsupported"])


# 12 --------------------------------------------------------------------------------------------
def test_12_repeated_recovery_does_not_duplicate(env):
    relay, oracle = env
    cid = ran(relay)
    sim = simulate(relay, cid)
    rv = confirm_and_approve(relay, cid, sim["simulation_id"])
    repair.apply(relay, cid, rv["plan_id"], rv["digest"])
    after = oracle.rows(cid)
    keys = oracle.q("SELECT COUNT(*) n FROM applied_keys WHERE case_id=?", cid)[0]["n"]
    again = repair.apply(relay, cid, rv["plan_id"], rv["digest"])
    assert again["report"]["replay"]["additional_effects"] == 0 and again["report"]["replay"]["new_versions"] == 0
    assert oracle.rows(cid)["suppliers"] == after["suppliers"] and oracle.rows(cid)["holds"] == after["holds"]
    assert oracle.q("SELECT COUNT(*) n FROM applied_keys WHERE case_id=?", cid)[0]["n"] == keys
    assert tt.outcome(relay, cid, rv["plan_id"])["duplicates"] == 0


# 13 --------------------------------------------------------------------------------------------
def test_13_lost_response_resolved_by_independent_readback(env):
    relay, oracle = env
    cid = ran(relay)
    sim = simulate(relay, cid)
    rv = confirm_and_approve(relay, cid, sim["simulation_id"])
    relay.sandbox.set_fault(cid, "lose_ack", "release_hold")
    first = repair.apply(relay, cid, rv["plan_id"], rv["digest"])
    assert first["plan"]["state"] == "PARTIAL"
    step = next(s for s in first["plan"]["steps"] if s["action"] == "RELEASE_HOLD")
    assert step["state"] == "UNKNOWN"
    assert oracle.one(cid, "holds", "hold_id", "H7")["status"] == "RELEASED"   # it did commit
    second = repair.apply(relay, cid, rv["plan_id"], rv["digest"])
    assert second["plan"]["state"] == "VERIFIED_WITH_REVIEW"
    step = next(s for s in second["plan"]["steps"] if s["action"] == "RELEASE_HOLD")
    assert step["verification"].get("reconciled") is True
    holds = oracle.q("SELECT * FROM holds WHERE case_id=?", cid)
    assert len(holds) == 1 and holds[0]["version"] == 2       # released once, never twice
    assert oracle.rows(cid)["available"] == 10_000_000


# 14 --------------------------------------------------------------------------------------------
def test_14_renamed_ids_and_amounts(env):
    relay, oracle = env
    sc = w1_scenario(vendor_a="V11", vendor_b="V22", po_services="PO-71", po_tools="PO-81", hold_id="H71",
                     notice_id="N71", services_amount=3_000_000, tools_amount=200_000)
    cid = ran(relay, sc)
    sim = simulate(relay, cid, vendor="V22")
    imp = sim["impact"]
    assert (imp["affected_decisions"], imp["unchanged_decisions"]) == (4, 2)
    assert imp["reserved_paise"] == 3_000_000 and imp["potential_exposure_paise"] == 3_000_000   # not 60,000
    rows = rows_by_req(relay, cid, sim["simulation_id"])
    assert rows["G2"]["alternative"]["effect"]["payload"]["vendor_id"] == "V22"
    rv = confirm_and_approve(relay, cid, sim["simulation_id"])
    assert {o["target"] for o in rv["operations"]} == {"order:PO-71", "hold:H71", "vendor:V22", "notice:N71"}
    repair.apply(relay, cid, rv["plan_id"], rv["digest"])
    assert oracle.one(cid, "suppliers", "vendor_id", "V22")["purchase_approved"] == 0
    assert oracle.one(cid, "orders", "po_id", "PO-81")["status"] == "DRAFT"
    assert oracle.rows(cid)["available"] == 10_000_000 - 0


# 15 --------------------------------------------------------------------------------------------
def test_15_crustdata_failures_do_not_break_the_offline_demo(env, monkeypatch):
    relay, _ = env
    cid = ran(relay)
    monkeypatch.delenv("CRUSTDATA_API_KEY", raising=False)
    evidence._CACHE.clear()
    evidence._live_calls["n"] = 0
    out = tt.investigate(relay, cid, SERVICES, "Aster Services", None, None, live=True)
    assert out["lookup"]["status"] == "NO_KEY" and out["lookup"]["candidates"] == []
    assert any(f["kind"] == "INTERNAL_MAPPING_DISAGREES_WITH_REGISTER" for f in out["flags"])
    assert relay.journal.fact(cid, SERVICES)["revision"] == 1        # public evidence never changes a mapping

    def call(handler):
        client = httpx.Client(transport=httpx.MockTransport(handler))
        return evidence.identify("Aster", None, live=True, client=client, token="t")

    def boom(_):
        raise httpx.ReadTimeout("slow")
    assert call(boom)["status"] == "TIMEOUT"
    assert call(lambda r: httpx.Response(429))["status"] == "RATE_LIMITED"
    assert call(lambda r: httpx.Response(200, json={"oops": 1}))["status"] in ("MALFORMED", "EMPTY")
    assert call(lambda r: httpx.Response(200, content=b"not json"))["status"] == "MALFORMED"
    assert call(lambda r: httpx.Response(200, json=[]))["status"] == "EMPTY"
    seen = {}

    def by_id(r):
        seen["body"] = r.read()
        return httpx.Response(200, json=[{"matched_on": "628895", "match_type": "crustdata_company_id", "matches": [
            {"confidence_score": 1.0, "company_data": {"crustdata_company_id": 628895,
                                                         "basic_info": {"name": "Example", "primary_domain": "example.com"}}}]}])
    res = evidence.identify(None, None, live=True, client=httpx.Client(transport=httpx.MockTransport(by_id)), token="t",
                            company_id="628895")
    assert res["status"] == "OK" and b"crustdata_company_ids" in seen["body"] and res["candidates"][0]["company_id"] == 628895
    sim_out = tt.investigate(relay, cid, SERVICES, None, None, "SIM-1002", live=False)
    assert sim_out["lookup"]["source"] == "SIMULATED" and "fictional" in sim_out["lookup"]["label"].lower()
    sim = simulate(relay, cid)                                          # offline demo continues
    assert sim["impact"]["affected_decisions"] == 4
    assert len(tt.evidence_detail(relay, cid, SERVICES)["external"]) == 2


# extra: API contract ------------------------------------------------------------------------------
def test_api_time_travel_routes_scope_and_codes(tmp_path):
    from urllib.parse import quote
    from fastapi.testclient import TestClient
    from api import create_app
    c = TestClient(create_app(str(tmp_path)))
    cid = c.post("/cases", json={"scenario": "aster"}).json()["case_id"]
    other = c.post("/cases", json={"scenario": "aster"}).json()["case_id"]
    c.post(f"/cases/{cid}/run", json={"request_key": "k"})
    assert c.get(f"/cases/{cid}/evidence/{quote(SERVICES, safe='')}").status_code == 200
    assert c.get(f"/cases/{cid}/evidence/nope").status_code == 404
    bad = c.post(f"/cases/{cid}/corrections/simulate", json={"fact_key": SERVICES, "proposed": {"vendor_id": "V02"},
                                                            "reason": "x", "source_ref": "R1:G2"})
    assert bad.status_code == 422
    stale = c.post(f"/cases/{cid}/corrections/simulate", json={"fact_key": SERVICES, "proposed": {"vendor_id": "V02"},
                                                              "reason": "R1 says", "source_ref": "R1:G2",
                                                              "expected_revision": 9})
    assert stale.status_code == 409 and stale.json()["code"] == "STALE_REVISION"
    ro = c.post(f"/cases/{cid}/corrections/simulate", json={"fact_key": "register:G2", "proposed": {"vendor_id": "V9"},
                                                           "reason": "R1 says", "source_ref": "R1:G2"})
    assert ro.status_code == 422 and ro.json()["code"] == "READ_ONLY_EVIDENCE"
    s = c.post(f"/cases/{cid}/corrections/simulate", json={"fact_key": SERVICES, "proposed": {"vendor_id": "V02"},
                                                          "reason": "R1 says", "source_ref": "R1:G2"}).json()
    sid = s["simulation_id"]
    assert c.get(f"/cases/{other}/simulations/{sid}").status_code == 404
    assert c.post(f"/cases/{cid}/recovery/preview", json={"simulation_id": sid}).status_code == 404
    g = c.get(f"/cases/{cid}/simulations/{sid}/graph").json()
    ids = {n["id"] for n in g["nodes"]}
    assert all(e["source"] in ids and e["target"] in ids for e in g["edges"])
    assert {e["confidence"] for e in g["edges"]} <= {"VERIFIED_DEPENDENCY", "POSSIBLE_INFLUENCE", "UNKNOWN_DEPENDENCY"}
    cf = c.post(f"/cases/{cid}/corrections/{sid}/confirm").json()
    assert cf["new_version"] == 2 and cf["preserved_version"] == 1
    assert c.post(f"/cases/{cid}/corrections/{sid}/confirm").status_code == 409
    iid = c.app.state.relay.journal.incidents(cid)[0]["incident_id"]
    rep = c.get(f"/cases/{cid}/incidents/{iid}/report").json()
    assert rep["time_travel"]["affected_decisions"] == 4 and rep["time_travel"]["reserved"] == "₹45,000"
    assert c.get(f"/cases/{other}/incidents/{iid}/report").status_code == 404
