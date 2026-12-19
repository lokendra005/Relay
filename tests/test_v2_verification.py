"""v2 acceptance rows 01–09: the independent check, authority, drift, recovery and end state."""
import threading

import pytest

import register
import repair
import scan
from conftest import correct_services, finding_for, preview_approve, ran
from contracts import (ApproveRequest, Conflict, CorrectRequest, Denied, Invalid, Stale, scale_scenario, w1_scenario)
from tools import Relay
from workers import run_scenario


def statuses(relay, cid):
    sc = scan.latest_scan(relay.journal, cid)
    return {f["request_id"]: f["status"] for f in sc["findings"]}, sc


# ---------------------------------------------------------------- 01 baseline
def test_01_baseline_g2_missing_before_correction(env):
    relay, oracle = env
    cid = ran(relay)
    st, sc = statuses(relay, cid)
    assert st == {"G1": "VERIFIED", "G2": "MISSING"}
    assert sc["complete"] and sc["counts"]["distinct_expected"] == 2 and sc["counts"]["distinct_present"] == 1
    d = oracle.rows(cid)
    assert (len(d["suppliers"]), len(d["orders"]), len(d["holds"]), len(d["notices"])) == (1, 2, 1, 1)
    g2 = finding_for(relay, cid)
    assert g2["cause_status"] == "EXPLAINED" and g2["repairable"]
    ex = g2["explanation"]
    assert ex["disposition"] == "REUSE" and ex["consumed_alias"] == {"fact": "alias:Services", "revision": 1, "vendor_id": "V01"}
    # R1 is stored apart from worker facts and was never derived from them
    assert {r["request_id"]: r["vendor_id"] for r in register.requests(relay.journal, cid)} == {"G1": "V01", "G2": "V02"}
    assert not any(f["fact_key"].startswith("register") for f in relay.journal.facts(cid))


# ---------------------------------------------------------------- 02 silent omission
def test_02_silent_omission_found_with_unknown_cause(env):
    relay, oracle = env
    cid = relay.create_case(w1_scenario())
    res = run_scenario(relay, cid, "k", skip={"G2"})
    assert set(res["skipped"]) == {"G2", "G3", "G4", "G5"}          # dependents also never ran
    st, sc = statuses(relay, cid)
    assert st["G2"] == "MISSING"
    f = finding_for(relay, cid)
    assert f["cause_status"] == "UNKNOWN" and f["decision_id"] is None and not f["repairable"]
    assert "Cause unknown" in f["explanation"]["summary"]
    before = oracle.rows(cid)
    with pytest.raises(Invalid) as e:
        correct_services(relay, cid)
    assert e.value.code in ("NOT_REPAIRABLE", "ALIAS_MISMATCH")
    assert oracle.rows(cid) == before


# ---------------------------------------------------------------- 03 equal totals
def test_03_equal_totals_still_missing(env):
    relay, oracle = env
    cid = ran(relay)
    relay.sandbox.insert_unrelated_supplier(cid, "V77")
    st, sc = statuses(relay, cid)
    st, sc = (lambda s: ({f["request_id"]: f["status"] for f in s["findings"]}, s))(
        scan.run_scan(relay.journal, relay.sandbox, cid))
    assert len(oracle.rows(cid)["suppliers"]) == 2                     # two rows, two approved requests ...
    assert st["G2"] == "MISSING"                                       # ... but G2 is still missing
    assert sc["counts"]["unrelated_rows"] == 1 and sc["counts"]["distinct_present"] == 1


def _req(rid, v, terms="net30"):
    return {"request_id": rid, "vendor_id": v, "terms": terms, "alias": rid, "source_ref": f"R1:{rid}"}


def _snap(*rows, complete=True):
    return {"complete": complete, "suppliers": [{"supplier_id": f"S{i}", "vendor_id": v, "terms": t, "version": 1}
                                                for i, (v, t) in enumerate(rows, 1)]}


def test_03b_legit_duplicate_and_wrong_terms_conflict():
    dup = scan.compare([_req("A", "V01"), _req("B", "V01")], _snap(("V01", "net30")))
    assert [f["status"] for f in dup["findings"]] == ["VERIFIED", "VERIFIED"]
    assert dup["counts"]["distinct_expected"] == 1
    conf = scan.compare([_req("A", "V01"), _req("B", "V01", "net45")], _snap(("V01", "net30")))
    assert {f["status"] for f in conf["findings"]} == {"CONFLICT"}
    mism = scan.compare([_req("A", "V01", "net45")], _snap(("V01", "net30")))
    assert mism["findings"][0]["reason"] == "TERMS_MISMATCH"
    multi = scan.compare([_req("A", "V01")], _snap(("V01", "net30"), ("V01", "net30")))
    assert multi["findings"][0]["reason"] == "MULTIPLE_SUPPLIER_ROWS"
    amb = scan.compare([_req("A", None)], _snap())
    assert amb["findings"][0]["status"] == "UNKNOWN"


# ---------------------------------------------------------------- 04 bad read
@pytest.mark.parametrize("kind", ["timeout", "incomplete"])
def test_04_bad_read_is_unknown_and_blocks_repair(env, kind):
    relay, oracle = env
    cid = ran(relay)
    good = scan.latest_scan(relay.journal, cid)
    relay.sandbox.set_read_fault(cid, kind)
    bad = scan.run_scan(relay.journal, relay.sandbox, cid)
    assert not bad["complete"] and bad["error"]
    assert {f["status"] for f in bad["findings"]} == {"UNKNOWN"}
    assert not any(f["repairable"] for f in bad["findings"])
    with pytest.raises(Conflict):
        repair.correct(relay, cid, CorrectRequest(finding_id=next(f for f in good["findings"] if f["request_id"] == "G2")["finding_id"],
                                                  alias="Services", expected_alias_rev=1, new_vendor="V02",
                                                  evidence_ref="R1:G2", reason="should be blocked"))
    assert scan.get_scan(relay.journal, good["scan_id"])["findings"][1]["status"] == "MISSING"   # prior scans immutable


def test_04b_shared_wrong_id_is_undetectable_by_design(env):
    """Limitation: if R1 and the worker alias agree on the same wrong ID, the destination matches R1, so the
    checker reports VERIFIED. It proves consistency with the register, not truth. Contested evidence is escalated."""
    relay, _ = env
    sc = w1_scenario()
    sc.approved[1].vendor_id = "V01"                # register is wrong too
    cid = ran(relay, sc)
    st, _ = statuses(relay, cid)
    assert st == {"G1": "VERIFIED", "G2": "VERIFIED"}


def test_04c_status_independent_of_receipts_and_alias(env):
    relay, oracle = env
    cid = ran(relay)
    reqs = register.requests(relay.journal, cid)
    snap = relay.sandbox.read_snapshot(cid)
    pure = scan.compare(reqs, snap)
    # wipe every receipt and change the alias table: the expected count and statuses do not move
    with relay.journal.tx() as c:
        c.execute("DELETE FROM decisions WHERE case_id=?", (cid,))
        c.execute("DELETE FROM edges WHERE case_id=?", (cid,))
    repair.change_alias(relay, cid, "Services", 1, {"vendor_id": "V09"}, reviewer="test", reason="merge check",
                        evidence_ref="test")
    again = scan.run_scan(relay.journal, relay.sandbox, cid)
    assert [(f["request_id"], f["status"]) for f in again["findings"]] == \
        [(f["request_id"], f["status"]) for f in pure["findings"]]
    assert again["counts"]["distinct_expected"] == pure["counts"]["distinct_expected"] == 2
    assert next(f for f in again["findings"] if f["request_id"] == "G2")["cause_status"] == "UNKNOWN"


# ---------------------------------------------------------------- 05 impact
def test_05_preview_full_snapshot_unchanged_and_blockers(env):
    relay, oracle = env
    cid = ran(relay)
    cor = correct_services(relay, cid)
    before = (oracle.rows(cid), relay.sandbox.key_count(cid))
    pv = repair.preview(relay, cid, cor["correction_id"], scan.latest_scan(relay.journal, cid)["scan_id"])
    assert (oracle.rows(cid), relay.sandbox.key_count(cid)) == before
    assert len(pv["rows"]) == 4 and len(pv["controls"]) == 2
    assert len([s for s in pv["steps"] if s["action"] != "ESCALATE_NOTICE"]) == 3 and len(pv["escalations"]) == 1
    assert pv["blockers"] == []
    assert pv["snapshot"]["scan_id"] and pv["snapshot"]["register_revision"] == "R1"


def test_05b_outdated_scan_rejected(env):
    relay, _ = env
    cid = ran(relay)
    cor = correct_services(relay, cid)
    old = scan.latest_scan(relay.journal, cid)["scan_id"]
    scan.run_scan(relay.journal, relay.sandbox, cid)
    with pytest.raises(Conflict) as e:
        repair.preview(relay, cid, cor["correction_id"], old)
    assert e.value.code == "OUTDATED_SCAN"


def test_05c_cycle_or_missing_proof_blocks_automatic_repair(env):
    relay, _ = env
    cid = ran(relay)
    decs = relay.journal.decisions(cid)
    d3 = next(d for d in decs if d["verb"] == "draft_po")
    with relay.journal.tx() as c:   # corrupt the record: untracked inputs on D3
        c.execute("UPDATE decisions SET inputs='{\"values\":{},\"sources\":{}}' WHERE decision_id=?", (d3["decision_id"],))
    cor = correct_services(relay, cid)
    pv = repair.preview(relay, cid, cor["correction_id"])
    assert any("UNTRACKED_INPUTS" in b.get("problems", []) for b in pv["blockers"])
    assert not any(s["action"] == "PAUSE_ORDER" for s in pv["steps"])
    out = repair.affected(relay, cid, "fact:alias:Services", 1, {"vendor_id"})
    with relay.journal.tx() as c:   # add a back edge D4 -> D2 to form a cycle
        d2 = next(d for d in decs if d["disposition"] == "REUSE")
        d4 = next(d for d in decs if d["verb"] == "reserve")
        c.execute("INSERT INTO edges (case_id, src, src_revision, dst, kind, field_path) VALUES (?,?,?,?,?,?)",
                  (cid, f"dec:{d4['decision_id']}", 0, f"dec:{d2['decision_id']}", "hard", "x"))
    cyc = repair.affected(relay, cid, "fact:alias:Services", 1, {"vendor_id"})
    assert any(i["kind"] == "CYCLE" for i in cyc["issues"]) and len(out["nodes"]) == 4


# ---------------------------------------------------------------- 06 authority
def test_06_authority_checks_make_zero_changes(env):
    relay, oracle = env
    cid = ran(relay)
    f = finding_for(relay, cid)
    base = oracle.rows(cid)
    req = CorrectRequest(finding_id=f["finding_id"], alias="Services", expected_alias_rev=1, new_vendor="V02",
                         evidence_ref="R1:G2", reason="worker tries to fix itself")
    with pytest.raises(Denied):
        repair.correct(relay, cid, req, actor="sourcing")
    with pytest.raises(Conflict):
        repair.correct(relay, cid, req.model_copy(update={"expected_alias_rev": 7}))
    with pytest.raises(Invalid):
        repair.correct(relay, cid, req.model_copy(update={"new_vendor": "V09"}))
    with pytest.raises(Invalid):
        repair.correct(relay, cid, req.model_copy(update={"evidence_ref": "R1:G1"}))
    cor = repair.correct(relay, cid, req)
    pv = repair.preview(relay, cid, cor["correction_id"])
    with pytest.raises(Stale):
        repair.approve(relay, cid, pv["plan_id"], ApproveRequest(digest=pv["digest"][::-1], case_rev=pv["case_rev"], reason="x x x"))
    repair.approve(relay, cid, pv["plan_id"], ApproveRequest(digest=pv["digest"], case_rev=pv["case_rev"], reason="not approved", decision="reject"))
    with pytest.raises(Denied):
        repair.apply(relay, cid, pv["plan_id"], pv["digest"])
    assert oracle.rows(cid) == base
    assert relay.journal.incidents(cid)[0]["status"] == "OPEN"


def test_06b_altered_digest_on_apply(env):
    relay, oracle = env
    cid = ran(relay)
    pv = preview_approve(relay, cid, correct_services(relay, cid))
    base = oracle.rows(cid)
    with pytest.raises(Stale):
        repair.apply(relay, cid, pv["plan_id"], "0" * 64)
    assert oracle.rows(cid) == base


# ---------------------------------------------------------------- 07 drift
def test_07_hold_changed_after_approval_rejected_before_repair(env):
    relay, oracle = env
    cid = ran(relay)
    pv = preview_approve(relay, cid, correct_services(relay, cid))
    relay.sandbox.external_edit(cid, "hold:H7", amount_paise=4_600_000)
    base = oracle.rows(cid)
    with pytest.raises(Stale):
        repair.apply(relay, cid, pv["plan_id"], pv["digest"])
    assert oracle.rows(cid) == base and oracle.one(cid, "orders", "po_id", "PO-7")["status"] == "DRAFT"


def test_07b_hold_changed_just_after_pause_is_partial(env):
    relay, oracle = env
    cid = ran(relay)
    pv = preview_approve(relay, cid, correct_services(relay, cid))
    real = relay.sandbox.apply

    def spy(case_id, key, op, payload):
        out = real(case_id, key, op, payload)
        if op == "pause_order":
            relay.sandbox.external_edit(case_id, "hold:H7", amount_paise=4_400_000)
        return out
    relay.sandbox.apply = spy
    res = repair.apply(relay, cid, pv["plan_id"], pv["digest"])
    relay.sandbox.apply = real
    assert res["plan"]["state"] == "PARTIAL"
    st = {s["action"]: s["state"] for s in res["plan"]["steps"]}
    assert st["PAUSE_ORDER"] == "VERIFIED" and st["RELEASE_HOLD"] == "BLOCKED" and st["REGISTER_SUPPLIER"] == "PENDING"
    assert oracle.one(cid, "orders", "po_id", "PO-7")["status"] == "PAUSED"
    h7 = oracle.one(cid, "holds", "hold_id", "H7")
    assert h7["status"] == "ACTIVE" and h7["amount_paise"] == 4_400_000      # untouched by Relay
    assert relay.journal.incidents(cid)[0]["status"] == "OPEN"


# ---------------------------------------------------------------- 08 recovery
def test_08_race_two_applies_one_mutation_per_step(env):
    relay, oracle = env
    cid = ran(relay)
    pv = preview_approve(relay, cid, correct_services(relay, cid))
    out, errs = [], []

    def go():
        try:
            out.append(repair.apply(relay, cid, pv["plan_id"], pv["digest"]))
        except Exception as e:  # pragma: no cover
            errs.append(e)
    th = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in th]
    [t.join() for t in th]
    assert not errs and len(out) == 2
    for op in ("pause_order", "release_hold", "create_review_task"):
        assert oracle.q("SELECT COUNT(*) n FROM write_log WHERE case_id=? AND op=?", cid, op)[0]["n"] == 1
    assert sum(1 for o in out if "replay" in o["report"]) == 1


# ---------------------------------------------------------------- 09 end state
def test_09_end_state_and_zero_write_replay(env):
    relay, oracle = env
    cid = ran(relay)
    before_s1 = oracle.one(cid, "suppliers", "supplier_id", "S1")
    before_po8 = oracle.one(cid, "orders", "po_id", "PO-8")
    pv = preview_approve(relay, cid, correct_services(relay, cid))
    res = repair.apply(relay, cid, pv["plan_id"], pv["digest"])
    assert res["plan"]["state"] == "VERIFIED_WITH_REVIEW"
    assert res["report"]["after_scan_counts"]["verified"] == 2 and res["report"]["before_scan_id"] != res["report"]["after_scan_id"]
    st, _ = statuses(relay, cid)
    assert st == {"G1": "VERIFIED", "G2": "VERIFIED"}
    assert oracle.one(cid, "suppliers", "supplier_id", "S1") == before_s1
    assert oracle.one(cid, "orders", "po_id", "PO-8") == before_po8
    d = oracle.rows(cid)
    assert len(d["review_tasks"]) == 1 and d["notices"][0]["status"] == "SENT" and d["available"] == 10_000_000
    keys = oracle.q("SELECT COUNT(*) n FROM applied_keys WHERE case_id=?", cid)[0]["n"]
    rev = oracle.q("SELECT revision FROM dest_meta WHERE case_id=?", cid)[0]["revision"]
    rp = repair.apply(relay, cid, pv["plan_id"], pv["digest"])["report"]["replay"]
    assert rp["new_destination_keys"] == 0 and rp["new_versions"] == 0
    assert oracle.q("SELECT COUNT(*) n FROM applied_keys WHERE case_id=?", cid)[0]["n"] == keys
    assert oracle.q("SELECT revision FROM dest_meta WHERE case_id=?", cid)[0]["revision"] == rev


# ---------------------------------------------------------------- scale batch (page 7)
def test_scale_batch_counts(env):
    relay, oracle = env
    cid = relay.create_case(scale_scenario())
    res = run_scenario(relay, cid, "scale")
    sc = scan.get_scan(relay.journal, res["scan_id"])
    c = sc["counts"]
    assert (c["requests"], c["verified"], c["missing"]) == (100, 98, 2)
    assert (c["distinct_expected"], c["distinct_present"]) == (99, 97)
    assert {f["request_id"] for f in sc["findings"] if f["status"] == "MISSING"} == {"Q099", "Q100"}
    assert oracle.rows(cid)["writes"] == 97              # real creations, counted from the destination
