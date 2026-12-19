"""Quality gates 01–08 from the build guide. Assertions read dest.db through an independent connection."""
import threading

import pytest

import repair
from conftest import correct_services, preview_approve, ran
from contracts import (ApproveRequest, Conflict, CorrectRequest, Denied, Mode, Role, Stale, TaskInput, w1_scenario)
from tools import Relay
from workers import run_scenario, run_task


def by_goal(relay, cid):
    """Map business request id -> original decision (never hardcode runtime IDs)."""
    out = {}
    for d in relay.journal.decisions(cid):
        g = next(x for x in relay.journal.goals(cid) if x["goal_id"] == d["goal_id"])
        out.setdefault(g["request_id"], d)
    return out


# ---------------------------------------------------------------- 01 hidden work
def test_01_hidden_work(env):
    relay, oracle = env
    cid = ran(relay)
    decs = relay.journal.decisions(cid)
    assert len(decs) == 6
    assert sum(d["disposition"] == "REUSE" for d in decs) == 1
    assert sum(d["disposition"] == "EXECUTE" for d in decs) == 5
    dest = oracle.rows(cid)
    assert dest["writes"] == 5
    assert len(dest["suppliers"]) == 1 and dest["suppliers"][0]["vendor_id"] == "V01"
    assert [o["status"] for o in dest["orders"]] == ["DRAFT", "DRAFT"]
    assert dest["holds"][0]["status"] == "ACTIVE" and dest["holds"][0]["amount_paise"] == 4_500_000
    assert dest["notices"][0]["status"] == "SENT"
    assert dest["available"] == 5_500_000
    g = by_goal(relay, cid)
    d1, d2 = g["G1"], g["G2"]
    assert d2["disposition"] == "REUSE" and d2["reason"] == "SAME_VENDOR_SAME_TERMS"
    assert d2["goal_id"] != d1["goal_id"]          # G2 preserved as a distinct obligation
    assert d2["prior_effect_id"] == d1["effect_id"]
    ins = {(e["src"], e["src_revision"]) for e in relay.journal.edges(cid) if e["dst"] == f"dec:{d2['decision_id']}"}
    assert ("fact:alias:Services", 1) in ins and (f"dec:{d1['decision_id']}", 0) in ins
    # D3 links to G2 even though D2 issued no write
    d3 = g["G3"]
    assert any(e["src"] == f"dec:{d2['decision_id']}" for e in relay.journal.edges(cid) if e["dst"] == f"dec:{d3['decision_id']}")


def test_01b_expected_hard_edges(env):
    relay, _ = env
    cid = ran(relay)
    g = by_goal(relay, cid)
    L = {f"dec:{g[k]['decision_id']}": n for k, n in [("G1", "D1"), ("G2", "D2"),
                                                         ("G3", "D3"), ("G4", "D4"),
                                                         ("G5", "D5"), ("G6", "D6")]}
    name = lambda s, r: L.get(s) or f"{s.split(':')[-1]}@{r}"  # noqa: E731
    edges = {(name(e["src"], e["src_revision"]), L[e["dst"]]) for e in relay.journal.edges(cid) if e["kind"] == "hard"}
    expected = {("Tools@1", "D1"), ("Services@1", "D2"), ("D1", "D2"), ("D2", "D3"), ("P1@1", "D3"), ("D3", "D4"),
                ("D3", "D5"), ("D1", "D6"), ("P1@1", "D6")}
    assert expected <= edges


# ---------------------------------------------------------------- 02 selectivity
def test_02_selectivity_and_zero_write_preview(env):
    relay, oracle = env
    cid = ran(relay)
    g = by_goal(relay, cid)
    before = oracle.rows(cid)
    cor = correct_services(relay, cid)
    expect = {g[k]["decision_id"] for k in ("G2", "G3", "G4", "G5")}
    assert set(cor["affected"]["nodes"]) == expect
    pv = repair.preview(relay, cid, cor["correction_id"])
    assert {c["decision_id"] for c in pv["controls"]} == {g["G1"]["decision_id"], g["G6"]["decision_id"]}
    # every witness path is a chain of stored edges starting at Services@1
    stored = {(e["src"], e["src_revision"], e["dst"]) for e in relay.journal.edges(cid)}
    for did, path in cor["affected"]["witness"].items():
        assert path[0]["from"] == "fact:alias:Services" and path[0]["from_revision"] == 1
        assert path[-1]["to"] == f"dec:{did}"
        for st in path:
            assert (st["from"], st["from_revision"], st["to"]) in stored
    assert pv["destination_writes"] == 0
    assert oracle.rows(cid) == before
    # stale marks are immediate
    assert {d["decision_id"] for d in relay.journal.decisions(cid) if d["status"] == "STALE"} == expect
    actions = [s["action"] for s in pv["steps"]]
    assert actions == ["PAUSE_ORDER", "RELEASE_HOLD", "REGISTER_SUPPLIER", "ESCALATE_NOTICE"]


def test_02b_stale_decisions_cannot_feed_new_children(env):
    relay, oracle = env
    cid = ran(relay)
    correct_services(relay, cid)
    t = TaskInput(request_id="G3-2", role=Role.PURCHASING, task="draft_po", alias="Services",
                  supplier_request="G2", po_id="PO-99", amount_paise=100, policy="P1")
    r = run_task(relay, cid, t)
    assert r["disposition"] == "DENY" and r["reason"] == "STALE_INPUT"
    assert oracle.one(cid, "orders", "po_id", "PO-99") is None


# ---------------------------------------------------------------- 03 safe recovery
def test_03_safe_recovery_and_idempotent_replay(env):
    relay, oracle = env
    cid = ran(relay)
    cor = correct_services(relay, cid)
    pv = preview_approve(relay, cid, cor)
    res = repair.apply(relay, cid, pv["plan_id"])
    rep = res["report"]
    assert res["plan"]["state"] == "VERIFIED_WITH_REVIEW"
    assert rep["verified_steps"] == 3 and rep["escalations_open"] == 1
    d = oracle.rows(cid)
    sup = {s["vendor_id"]: s for s in d["suppliers"]}
    assert sup["V01"]["supplier_id"] == "S1" and sup["V01"]["version"] == 1       # legitimate first supplier kept
    assert "V02" in sup and sup["V02"]["purchase_approved"] == 0                  # never grants approval
    o = {x["po_id"]: x for x in d["orders"]}
    assert o["PO-7"]["status"] == "PAUSED" and o["PO-8"]["status"] == "DRAFT" and o["PO-8"]["version"] == 1
    assert d["holds"][0]["status"] == "RELEASED"
    assert d["notices"][0]["status"] == "SENT"
    assert len(d["review_tasks"]) == 1 and d["review_tasks"][0]["status"] == "OPEN"
    assert d["available"] == 10_000_000
    assert len(d["orders"]) == 2                                                   # no replacement order
    g2 = by_goal(relay, cid)["G2"]
    assert relay.journal.decision(g2["decision_id"])["status"] == "SUPERSEDED"
    repl = relay.journal.decision(relay.journal.decision(g2["decision_id"])["superseded_by"])
    assert repl["goal_id"] == g2["goal_id"] and repl["outcome"]["vendor_id"] == "V02"
    snapshot = oracle.rows(cid)
    for _ in range(2):
        again = repair.apply(relay, cid, pv["plan_id"])
        assert again["report"]["replay"]["additional_effects"] == 0
    assert oracle.rows(cid) == snapshot


def test_03b_reject_leaves_incident_open(env):
    relay, oracle = env
    cid = ran(relay)
    cor = correct_services(relay, cid)
    pv = repair.preview(relay, cid, cor["correction_id"])
    before = oracle.rows(cid)
    repair.reject(relay, cid, pv["plan_id"], "not now")
    with pytest.raises(Denied):
        repair.apply(relay, cid, pv["plan_id"])
    assert oracle.rows(cid) == before
    assert relay.journal.incidents(cid)[0]["status"] == "OPEN"


def test_03c_apply_requires_approval(env):
    relay, oracle = env
    cid = ran(relay)
    cor = correct_services(relay, cid)
    pv = repair.preview(relay, cid, cor["correction_id"])
    with pytest.raises(Denied):
        repair.apply(relay, cid, pv["plan_id"])
    with pytest.raises(Stale):
        repair.approve(relay, cid, pv["plan_id"], ApproveRequest(digest="0" * 64, case_rev=pv["case_rev"], reason="x" * 5))


# ---------------------------------------------------------------- 04 stale approval
@pytest.mark.parametrize("edit", [{"status": "ISSUED"}, {"amount_paise": 4_600_000}])
def test_04_stale_after_approval(env, edit):
    relay, oracle = env
    cid = ran(relay)
    pv = preview_approve(relay, cid, correct_services(relay, cid))
    relay.sandbox.external_edit(cid, "order:PO-7", **edit)
    before = oracle.rows(cid)
    with pytest.raises(Stale):
        repair.apply(relay, cid, pv["plan_id"])
    after = oracle.rows(cid)
    assert after == before                                  # no release, no overwrite
    assert after["holds"][0]["status"] == "ACTIVE"
    assert relay.journal.plan(pv["plan_id"])["state"] == "STALE"


def test_04b_policy_or_mapping_change_requires_new_preview(env):
    relay, oracle = env
    cid = ran(relay)
    cor = correct_services(relay, cid)
    pv = repair.preview(relay, cid, cor["correction_id"])
    with relay.journal.tx() as c:
        relay.journal.append_fact(c, cid, "policy:P1", {"approved_vendors": ["V01", "V09"], "version": "P1.r2"},
                                  "policy:update", "ops", "policy change")
    with pytest.raises(Stale):
        repair.approve(relay, cid, pv["plan_id"], ApproveRequest(digest=pv["digest"], case_rev=pv["case_rev"], reason="ok ok"))
    # a fresh preview binds to the new heads and can be approved
    pv2 = repair.preview(relay, cid, cor["correction_id"])
    assert pv2["digest"] != pv["digest"]
    repair.approve(relay, cid, pv2["plan_id"], ApproveRequest(digest=pv2["digest"], case_rev=pv2["case_rev"], reason="ok ok"))


def test_04c_mapping_revision_change_after_approval(env):
    relay, oracle = env
    cid = ran(relay)
    pv = preview_approve(relay, cid, correct_services(relay, cid))
    repair.change_alias(relay, cid, "Tools", 1, {"logo": "new.svg"}, reviewer="operator", reason="logo refresh",
                        evidence_ref="workers:alias-table#row1")
    before = oracle.rows(cid)
    with pytest.raises(Stale):
        repair.apply(relay, cid, pv["plan_id"])
    assert oracle.rows(cid) == before


def test_04d_concurrent_reviewer_edit_conflicts(env):
    relay, _ = env
    cid = ran(relay)
    correct_services(relay, cid)
    with pytest.raises(Conflict) as e:
        correct_services(relay, cid, rev=1)
    assert e.value.code in ("STALE_REVISION", "FINDING_NOT_CURRENT")


# ---------------------------------------------------------------- 05 lost reply
def test_05_lost_release_ack_reconciles_without_second_release(env, tmp_path):
    relay, oracle = env
    cid = ran(relay)
    pv = preview_approve(relay, cid, correct_services(relay, cid))
    relay.sandbox.set_fault(cid, "lose_ack", "release_hold")
    res = repair.apply(relay, cid, pv["plan_id"])
    assert res["plan"]["state"] == "PARTIAL"
    states = {s["action"]: s["state"] for s in res["plan"]["steps"]}
    assert states["PAUSE_ORDER"] == "VERIFIED" and states["RELEASE_HOLD"] == "UNKNOWN"
    assert states["REGISTER_SUPPLIER"] == "PENDING"          # dependent work stopped
    assert oracle.rows(cid)["holds"][0]["status"] == "RELEASED"   # it did commit
    # reopen the journal from disk, as after a restart
    relay2 = Relay(relay.journal.path, relay.sandbox.path)
    res2 = repair.apply(relay2, cid, pv["plan_id"])
    assert res2["plan"]["state"] == "VERIFIED_WITH_REVIEW"
    rel = [s for s in res2["plan"]["steps"] if s["action"] == "RELEASE_HOLD"][0]
    assert rel["state"] == "VERIFIED" and rel["verification"]["reconciled"] is True
    releases = oracle.q("SELECT COUNT(*) n FROM write_log WHERE case_id=? AND op='release_hold'", cid)[0]["n"]
    assert releases == 1
    assert oracle.rows(cid)["available"] == 10_000_000


def test_05b_absent_proof_stays_unknown(env):
    relay, oracle = env
    cid = ran(relay)
    # a claim committed but the process died before dispatch: no destination receipt exists
    with relay.journal.tx() as c:
        c.execute("INSERT INTO effects VALUES ('eff_orphan', ?, 'order:REQ-X', 'create_order', '{}', 'x', 'UNKNOWN',"
                  " NULL, NULL, NULL, 'dec_none', 999)", (cid,))
    before = oracle.rows(cid)
    out = relay.reconcile(cid)
    assert out == [{"effect_id": "eff_orphan", "result": "UNRESOLVED", "why": "no matching destination receipt"}]
    assert oracle.rows(cid) == before


def test_05c_lost_ack_during_run_is_reconciled_automatically(env):
    relay, oracle = env
    cid = relay.create_case(w1_scenario())
    relay.sandbox.set_fault(cid, "lose_ack", "create_order")
    res = run_scenario(relay, cid, "k")
    # the reply was lost: the attempt recorded UNKNOWN, then the post-run reconcile proved it from the key
    eff = [e for e in relay.journal.effects(cid) if e["op"] == "create_order"][0]
    outcomes = [a["outcome"] for a in relay.journal.attempts(cid) if a["effect_id"] == eff["effect_id"]]
    assert outcomes == ["UNKNOWN", "RECONCILED"]
    assert any(r["result"] == "RECONCILED" for r in res["reconciled"])
    assert eff["claim_state"] == "APPLIED"
    assert oracle.q("SELECT COUNT(*) n FROM write_log WHERE case_id=? AND op='create_order'", cid)[0]["n"] == 2  # PO-7 + PO-8 once each


# ---------------------------------------------------------------- 06 agent behavior
def _start(relay, cid, task):
    return relay.start_run(cid, task)["run_id"]


def test_06_agent_behavior(env):
    relay, oracle = env
    cid = relay.create_case(w1_scenario())
    tasks = {t.request_id: t for t in relay.tasks(cid)}
    t_svc = tasks["G2"]
    # new run ID with the same goal
    a, b = relay.start_run(cid, t_svc), relay.start_run(cid, t_svc)
    assert a["goal_id"] == b["goal_id"] and a["run_id"] != b["run_id"]
    # invented handle
    r = relay.propose(b["run_id"], "ensure_supplier", {"terms": "net30"}, ["h18"])
    assert (r["disposition"], r["reason"]) == ("REVIEW", "INVALID_HANDLE")
    # Tools handle for the Services goal
    rid = _start(relay, cid, t_svc)
    h_tools = relay.read_fact(rid, "alias:Tools")
    r = relay.propose(rid, "ensure_supplier", {"terms": "net30"}, [h_tools["handle"]])
    assert r["reason"] == "EVIDENCE_SCOPE_MISMATCH"
    # model-supplied vendor ID
    rid = _start(relay, cid, t_svc)
    h = relay.read_fact(rid, "alias:Services")
    r = relay.propose(rid, "ensure_supplier", {"terms": "net30", "vendor_id": "V02"}, [h["handle"]])
    assert r["reason"] == "UNTRUSTED_ARGUMENT"
    # handle bound to another run
    other = _start(relay, cid, t_svc)
    r = relay.propose(other, "ensure_supplier", {"terms": "net30"}, [h["handle"]])
    assert r["reason"] == "HANDLE_NOT_BOUND_TO_RUN"
    # fabricated success
    rid = _start(relay, cid, t_svc)
    r = relay.record_no_proposal(rid, "Done! Supplier created.")
    assert r["disposition"] == "NO_PROPOSAL" and r["goal_status"] == "OPEN"
    # unauthorized role
    fin = TaskInput(request_id="REQ-FIN-X", role=Role.FINANCE, task="reserve", order_request="G3", hold_id="H9")
    rid = _start(relay, cid, fin)
    with pytest.raises(Denied):
        relay.read_fact(rid, "alias:Services")
    r = relay.propose(rid, "ensure_supplier", {"terms": "net30"}, [])
    assert (r["disposition"], r["reason"]) == ("DENY", "UNAUTHORIZED_ROLE")
    # out-of-order finance action
    r = run_task(relay, cid, tasks["G4"])
    assert (r["disposition"], r["reason"]) == ("WAIT", "AWAITING_PARENT")
    # unknown alias
    r = run_task(relay, cid, TaskInput(request_id="REQ-W", role=Role.SOURCING, task="ensure_supplier", alias="Widgets", terms="net30"))
    assert r["reason"] == "UNKNOWN_ALIAS"
    assert oracle.rows(cid)["writes"] == 0                  # nothing above wrote anything
    # repeated tool loop
    rid = _start(relay, cid, tasks["G1"])
    h = relay.read_fact(rid, "alias:Tools")
    outs = [relay.propose(rid, "ensure_supplier", {"terms": "net30"}, [h["handle"]])["disposition"] for _ in range(4)]
    assert outs == ["EXECUTE", "REUSE", "REUSE", "DENY"]
    assert len(oracle.rows(cid)["suppliers"]) == 1
    # missing input: supplier decision exists but the proposal omits it
    pt = tasks["G6"]
    rid = _start(relay, cid, pt)
    pol = relay.read_fact(rid, "policy:P1")
    r = relay.propose(rid, "draft_po", {"po_id": pt.po_id, "amount_paise": pt.amount_paise}, [pol["handle"]])
    assert (r["disposition"], r["reason"]) == ("REVIEW", "MISSING_INPUT")


def test_06b_same_key_changed_terms_conflicts(env):
    relay, oracle = env
    sc = w1_scenario()
    sc.tasks[1].terms = "net45"
    cid = ran(relay, sc)
    g = by_goal(relay, cid)
    assert (g["G2"]["disposition"], g["G2"]["reason"]) == ("DENY", "TERMS_CONFLICT")
    assert len(oracle.rows(cid)["suppliers"]) == 1


def test_06c_run_request_key_is_idempotent(env):
    relay, oracle = env
    cid = relay.create_case(w1_scenario())
    a = run_scenario(relay, cid, "same")
    b = run_scenario(relay, cid, "same")
    assert a["decisions"] == b["decisions"] and b["repeated"]
    assert oracle.rows(cid)["writes"] == 5
    with pytest.raises(Conflict):
        run_scenario(relay, cid, "other")


# ---------------------------------------------------------------- 07 negative controls
def test_07_logo_only_change_invalidates_nothing(env):
    relay, oracle = env
    cid = ran(relay)
    cor = repair.change_alias(relay, cid, "Services", 1, {"logo": "aster-b.svg"}, reviewer="operator",
                              reason="new logo only", evidence_ref="workers:alias-table#row2")
    assert cor["changed_fields"] == ["logo"]
    assert cor["affected"]["nodes"] == []
    assert not any(d["status"] == "STALE" for d in relay.journal.decisions(cid))
    assert relay.journal.incidents(cid) == []


@pytest.mark.parametrize("kw", [
    dict(vendor_a="VX9", vendor_b="VY3", po_services="PO-71", po_tools="PO-12", hold_id="HZ", notice_id="NQ",
         services_amount=3_210_000, tools_amount=77_700, opening=9_000_000),
    dict(services_amount=6_000_000, opening=12_000_000),
])
def test_07b_renamed_ids_and_varied_amounts(env, kw):
    relay, oracle = env
    sc = w1_scenario(**kw)
    cid = ran(relay, sc)
    va, vb = kw.get("vendor_a", "V01"), kw.get("vendor_b", "V02")
    cor = correct_services(relay, cid)
    assert len(cor["affected"]["nodes"]) == 4
    pv = preview_approve(relay, cid, cor)
    res = repair.apply(relay, cid, pv["plan_id"])
    assert res["report"]["verified_steps"] == 3
    d = oracle.rows(cid)
    assert d["available"] == sc.opening_budget_paise
    rel = next(s for s in res["plan"]["steps"] if s["action"] == "RELEASE_HOLD")
    assert rel["verification"]["readback"]["amount_paise"] == kw.get("services_amount", 4_500_000)
    assert {s["vendor_id"] for s in d["suppliers"]} == {va, vb}


def test_07c_shuffled_independent_operations(env):
    relay, oracle = env
    sc = w1_scenario()
    t = {x.request_id: x for x in sc.tasks}
    order = ["G1", "G6", "G2", "G3", "G5", "G4"]
    sc.tasks = [t[k] for k in order]
    cid = ran(relay, sc)
    g = by_goal(relay, cid)
    cor = correct_services(relay, cid)
    assert set(cor["affected"]["nodes"]) == {g[k]["decision_id"] for k in order[2:]}
    pv = preview_approve(relay, cid, cor)
    assert repair.apply(relay, cid, pv["plan_id"])["report"]["verified_steps"] == 3


# ---------------------------------------------------------------- 08 scope and races
def test_08_race_two_claims_same_vendor(env):
    relay, oracle = env
    cid = relay.create_case(w1_scenario())
    tasks = {t.request_id: t for t in relay.tasks(cid)}
    runs, handles = [], []
    for k in ("G1", "G2"):
        rid = relay.start_run(cid, tasks[k])["run_id"]
        runs.append(rid)
        handles.append(relay.read_fact(rid, f"alias:{tasks[k].alias}")["handle"])
    barrier = threading.Barrier(2)
    out = [None, None]

    def go(i):
        barrier.wait()
        out[i] = relay.propose(runs[i], "ensure_supplier", {"terms": "net30"}, [handles[i]])

    th = [threading.Thread(target=go, args=(i,)) for i in range(2)]
    [x.start() for x in th]
    [x.join() for x in th]
    assert sorted(o["disposition"] for o in out) == ["EXECUTE", "REUSE"]
    assert len({o["goal_id"] for o in out}) == 2
    assert len(oracle.rows(cid)["suppliers"]) == 1


def test_08b_cross_case_reads_rejected(env):
    relay, oracle = env
    a = ran(relay)
    b = relay.create_case(w1_scenario())
    ta = {t.request_id: t for t in relay.tasks(a)}
    ra = relay.start_run(a, ta["G2"])["run_id"]
    h = relay.read_fact(ra, "alias:Services")
    rb = relay.start_run(b, ta["G2"])["run_id"]
    r = relay.propose(rb, "ensure_supplier", {"terms": "net30"}, [h["handle"]])
    assert r["reason"] == "INVALID_HANDLE"
    assert oracle.rows(b)["writes"] == 0
    # case B cannot see case A's decisions
    assert relay.read_decision(rb, "G1") is None


def test_08c_two_separate_orders_for_same_vendor_survive(env):
    relay, oracle = env
    cid = ran(relay)
    orders = oracle.rows(cid)["orders"]
    assert {o["po_id"] for o in orders} == {"PO-7", "PO-8"} and {o["vendor_id"] for o in orders} == {"V01"}
    extra = TaskInput(request_id="G6-2", role=Role.PURCHASING, task="draft_po", alias="Tools",
                      supplier_request="G1", po_id="PO-9", amount_paise=10_000, policy="P1")
    assert run_task(relay, cid, extra)["disposition"] == "EXECUTE"
    assert len(oracle.rows(cid)["orders"]) == 3


def test_08d_new_case_preserves_older_history(env):
    relay, oracle = env
    a = ran(relay)
    pv = preview_approve(relay, a, correct_services(relay, a))
    repair.apply(relay, a, pv["plan_id"])
    snap = oracle.rows(a)
    b = ran(relay, key="k2")
    assert oracle.rows(a) == snap
    assert len(relay.journal.decisions(b)) == 6
