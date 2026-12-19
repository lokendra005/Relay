"""HTTP contract, Crustdata adapter (mocked transport) and the optional model worker (mocked client)."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

import evidence
from api import create_app
from conftest import Oracle
from contracts import Mode, Role, TaskInput, w1_scenario
from model_agent import model_sourcing_worker
from tools import Relay
from workers import run_task


@pytest.fixture
def client(tmp_path):
    app = create_app(str(tmp_path))
    return TestClient(app), Oracle(str(tmp_path / "dest.db"))


def _start(c):
    cid = c.post("/cases", json={"scenario": "aster"}).json()["case_id"]
    run = c.post(f"/cases/{cid}/run", json={"mode": "scripted", "request_key": "k"}).json()
    return cid, run


def _g2(c, cid):
    st = c.get(f"/cases/{cid}/state").json()
    return next(f for f in st["scan"]["findings"] if f["request_id"] == "G2"), st


def test_http_end_to_end(client):
    c, oracle = client
    assert c.get("/health").json()["ok"]
    cid, r1 = _start(c)
    assert r1["run_id"] and r1["scan_id"]
    assert c.post(f"/cases/{cid}/run", json={"mode": "scripted", "request_key": "k"}).json()["run_id"] == r1["run_id"]
    bad = c.post(f"/cases/{cid}/run", json={"mode": "model", "request_key": "k"})
    assert bad.status_code == 409 and set(bad.json()) >= {"code", "message", "retryable"}
    g2, st = _g2(c, cid)
    assert g2["status"] == "MISSING" and st["scan"]["counts"]["verified"] == 1
    assert st["case_rev"] == 1 and st["scorecard"]["available"] == "₹55,000"
    det = c.get(f"/cases/{cid}/findings/{g2['finding_id']}").json()
    assert det["register_row"]["vendor_id"] == "V02" and det["receipt"]["reason"] == "SAME_VENDOR_SAME_TERMS"
    assert det["consumed_alias"] == {"fact": "alias:Services", "revision": 1, "vendor_id": "V01"}
    assert c.get(f"/cases/{cid}/findings/nope").status_code == 404
    # identify is advisory, simulated by default, and changes nothing
    before = oracle.rows(cid)
    lk = c.post(f"/cases/{cid}/identify", json={"name": "Aster Services"}).json()
    assert lk["source"] == "SIMULATED" and len(lk["candidates"]) == 2 and oracle.rows(cid) == before
    body = {"finding_id": g2["finding_id"], "alias": "Services", "expected_alias_rev": 1, "new_vendor": "V02",
            "evidence_ref": "R1:G2", "reason": "register R1 lists V02"}
    assert c.post(f"/cases/{cid}/correct", json=body | {"expected_alias_rev": 5}).status_code == 409
    assert c.post(f"/cases/{cid}/correct", json={"alias": "Services"}).status_code == 422
    cor = c.post(f"/cases/{cid}/correct", json=body).json()
    assert cor["case_rev"] == 2
    _, st = _g2(c, cid)
    pv = c.post(f"/cases/{cid}/preview", json={"correction_id": cor["correction_id"], "scan_id": st["scan"]["scan_id"]}).json()
    assert oracle.rows(cid) == before and len(pv["rows"]) == 4 and len(pv["controls"]) == 2
    pid = pv["plan_id"]
    assert c.post(f"/cases/{cid}/plans/{pid}/apply", json={"digest": pv["digest"]}).status_code == 403
    assert c.post(f"/cases/{cid}/plans/{pid}/approve",
                  json={"digest": "bad", "case_rev": pv["case_rev"], "reason": "ok ok"}).status_code == 409
    ok = c.post(f"/cases/{cid}/plans/{pid}/approve", json={"digest": pv["digest"], "case_rev": pv["case_rev"],
                                                          "reason": "reviewed", "decision": "approve"}).json()
    assert ok["state"] == "APPROVED" and ok["approved_by"] == "operator"
    res = c.post(f"/cases/{cid}/plans/{pid}/apply", json={"digest": pv["digest"]}).json()
    assert res["report_id"] and res["report"]["verified_steps"] == 3 and res["report"]["after_scan_counts"]["verified"] == 2
    snap = oracle.rows(cid)
    rep = c.post(f"/cases/{cid}/plans/{pid}/apply", json={"digest": pv["digest"]}).json()
    assert rep["report"]["replay"]["new_destination_keys"] == 0 and oracle.rows(cid) == snap
    report = c.get(f"/cases/{cid}/report").json()
    assert report["before_scan_id"] and report["after_scan_id"] and report["plan"]["state"] == "VERIFIED_WITH_REVIEW"
    import re
    assert all(x["reviewer"].startswith("redacted:") for x in report["corrections"])
    assert not re.search(r"\bh_[0-9a-f]{10}\b", json.dumps(report)) and not re.search(r"\bcall_[0-9a-f]{10}\b", json.dumps(report))
    st = c.get(f"/cases/{cid}/state").json()
    assert st["scan"]["counts"]["verified"] == 2


def test_http_stale_plan_via_outside_edit(client):
    c, oracle = client
    cid, run = _start(c)
    g2, st = _g2(c, cid)
    cor = c.post(f"/cases/{cid}/correct", json={"finding_id": g2["finding_id"], "alias": "Services", "expected_alias_rev": 1,
                                                "new_vendor": "V02", "evidence_ref": "R1:G2", "reason": "register"}).json()
    pv = c.post(f"/cases/{cid}/preview", json={"correction_id": cor["correction_id"], "scan_id": st["scan"]["scan_id"]}).json()
    c.post(f"/cases/{cid}/plans/{pv['plan_id']}/approve", json={"digest": pv["digest"], "case_rev": pv["case_rev"], "reason": "ok ok"})
    c.post(f"/cases/{cid}/sandbox/external-edit", json={"resource": "order:PO-7", "status": "ISSUED"})
    r = c.post(f"/cases/{cid}/plans/{pv['plan_id']}/apply", json={"digest": pv["digest"]})
    assert r.status_code == 409 and r.json()["code"] == "STALE_PLAN" and r.json()["retryable"] is True
    assert oracle.one(cid, "holds", "hold_id", "H7")["status"] == "ACTIVE"


def test_http_bad_read_scan(client):
    c, _ = client
    cid, _ = _start(c)
    c.post(f"/cases/{cid}/sandbox/faults", json={"read_fault": "timeout"})
    sc = c.post(f"/cases/{cid}/scan", json={"batch_id": "B1"}).json()
    assert sc["complete"] is False and {f["status"] for f in sc["findings"]} == {"UNKNOWN"}
    assert c.post(f"/cases/{cid}/scan", json={"batch_id": "B9"}).status_code == 404


def test_model_mode_without_key_is_explicitly_unavailable(client, monkeypatch):
    c, oracle = client
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    cid = c.post("/cases", json={"scenario": "aster"}).json()["case_id"]
    r = c.post(f"/cases/{cid}/run", json={"request_key": "k", "mode": "model"})
    assert r.status_code == 400 and r.json()["code"] == "MODEL_UNAVAILABLE"
    assert oracle.rows(cid)["writes"] == 0              # no silent fallback to scripted


# ---------------------------------------------------------------- Crustdata adapter
def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_crustdata_multiple_matches_and_headers():
    seen = {}

    def h(req):
        seen.update(dict(req.headers))
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, headers={"x-credits-used": "1"}, json=[{"matched_on": "name", "matches": [
            {"confidence_score": 0.9, "company_data": {"crustdata_company_id": 1, "basic_info": {"name": "A", "primary_domain": "a.com"}}},
            {"confidence_score": 0.7, "company_data": {"crustdata_company_id": 2, "basic_info": {"name": "B", "primary_domain": "b.com"}}}]}])
    r = evidence.identify("Serve Robotics", live=True, client=_client(h), token="t")
    assert r["status"] == "OK" and len(r["candidates"]) == 2 and r["usage"]["credits"] == "1"
    assert seen["authorization"] == "Bearer t" and seen["x-api-version"] == "2025-11-01"
    assert seen["body"] == {"names": ["Serve Robotics"]}
    cmp = evidence.compare(r["candidates"], {"domain": "b.com"})
    assert cmp["advisory"] == "MISMATCH" and cmp["opens_review"]


def test_crustdata_domain_query():
    def h(req):
        assert json.loads(req.content) == {"domains": ["serverobotics.com"]}
        return httpx.Response(200, json=[{"matched_on": "domain", "matches": []}])
    assert evidence.identify(domain="serverobotics.com", live=True, client=_client(h), token="t")["status"] == "EMPTY"


@pytest.mark.parametrize("status,expect", [(401, "DENIED"), (403, "DENIED"), (429, "RATE_LIMITED"), (500, "HTTP_ERROR")])
def test_crustdata_errors_visible(status, expect):
    r = evidence.identify("x", live=True, client=_client(lambda req: httpx.Response(status, json={})), token="t")
    assert "t" not in str(r.get("error"))
    assert r["status"] == expect and r["candidates"] == []


def test_crustdata_malformed_timeout_and_no_key(monkeypatch):
    r = evidence.identify("x", live=True, client=_client(lambda req: httpx.Response(200, json=[{"matches": [{"bad": 1}]}])), token="t")
    assert r["status"] == "MALFORMED"

    def slow(req):
        raise httpx.ReadTimeout("slow", request=req)
    assert evidence.identify("x", live=True, client=_client(slow), token="t")["status"] == "TIMEOUT"
    monkeypatch.delenv("CRUSTDATA_API_KEY", raising=False)
    assert evidence.identify("x", live=True)["status"] == "NO_KEY"


# ---------------------------------------------------------------- optional model worker (mocked)
class FakeMessages:
    def __init__(self, script):
        self.script, self.calls = list(script), []

    def create(self, **kw):
        self.calls.append(kw)
        content = self.script.pop(0)
        if callable(content):
            content = content(kw)
        return type("R", (), {"content": content})()


class FakeClient:
    def __init__(self, script):
        self.messages = FakeMessages(script)


def _services_run(tmp_path):
    relay = Relay(str(tmp_path / "j.db"), str(tmp_path / "d.db"))
    cid = relay.create_case(w1_scenario())
    tasks = {t.request_id: t for t in relay.tasks(cid)}
    run_task(relay, cid, tasks["G1"])
    run_id = relay.start_run(cid, tasks["G2"], mode=Mode.MODEL)["run_id"]
    return relay, cid, run_id, tasks["G2"]


def _last_handle(kw):
    tr = kw["messages"][-1]["content"][0]
    assert tr["type"] == "tool_result" and tr["tool_use_id"] == "tu1"
    return tr["content"].split("'handle': '")[1].split("'")[0]


def test_model_worker_happy_path(tmp_path):
    relay, cid, run_id, t = _services_run(tmp_path)
    fc = FakeClient([
        [{"type": "tool_use", "id": "tu1", "name": "read_mapping", "input": {"alias": "Services"}}],
        lambda kw: [{"type": "tool_use", "id": "tu2", "name": "propose_ensure",
                     "input": {"evidence": _last_handle(kw), "terms": "net30"}}],
    ])
    r = model_sourcing_worker(relay, run_id, t, client=fc)
    assert r["disposition"] == "REUSE" and r["tool_call_id"] == "tu2" and r["mode"] == "model"
    # assistant tool blocks were preserved in the transcript
    assert fc.messages.calls[1]["messages"][1]["role"] == "assistant"


@pytest.mark.parametrize("script,reason", [
    ([[{"type": "text", "text": "All done, supplier onboarded."}]], "NO_TOOL_CALL"),
    ([[{"type": "tool_use", "id": "tu1", "name": "propose_ensure", "input": {"evidence": "h18", "terms": "net30"}}]], "INVALID_HANDLE"),
    ([[{"type": "tool_use", "id": "tu1", "name": "read_mapping", "input": {"alias": "Tools"}}]], "EVIDENCE_SCOPE_MISMATCH"),
    ([[{"type": "tool_use", "id": "tu1", "name": "delete_everything", "input": {}}]], "UNKNOWN_TOOL"),
    ([[{"type": "tool_use", "id": "tu1", "name": "read_mapping", "input": {"alias": "Services"}}]] * 4, "TURN_LIMIT"),
])
def test_model_worker_stops_safely(tmp_path, script, reason):
    relay, cid, run_id, t = _services_run(tmp_path)
    r = model_sourcing_worker(relay, run_id, t, client=FakeClient(script))
    assert r["reason"] == reason
    assert r["disposition"] in ("REVIEW", "DENY", "NO_PROPOSAL")
    assert relay.sandbox.snapshot(cid)["writes"] == 1      # only D1's supplier


def test_model_worker_vendor_id_rejected(tmp_path):
    relay, cid, run_id, t = _services_run(tmp_path)
    fc = FakeClient([
        [{"type": "tool_use", "id": "tu1", "name": "read_mapping", "input": {"alias": "Services"}}],
        lambda kw: [{"type": "tool_use", "id": "tu2", "name": "propose_ensure",
                     "input": {"evidence": _last_handle(kw), "terms": "net30", "vendor_id": "V02"}}],
    ])
    assert model_sourcing_worker(relay, run_id, t, client=fc)["reason"] == "UNTRUSTED_ARGUMENT"


def test_lookup_cache_and_cap(monkeypatch):
    evidence._CACHE.clear(); evidence._live_calls["n"] = 0
    calls = []

    def h(req):
        calls.append(1)
        return httpx.Response(200, json=[{"matched_on": "name", "match_type": "exact", "matches": [
            {"confidence_score": 0.9, "company_data": {"crustdata_company_id": 7, "basic_info": {"name": "Serve Robotics"}}}]}])
    cl = _client(h)
    a = evidence.lookup("Serve Robotics", live=True, client=cl, token="t")
    b = evidence.lookup("  serve robotics ", live=True, client=cl, token="t")
    assert a["status"] == "OK" and b["cached"] and len(calls) == 1
    assert a["candidates"][0]["primary_domain"] is None and a["candidates"][0]["match_type"] == "exact"
    evidence.lookup(domain="serverobotics.com", live=True, client=cl, token="t")
    capped = evidence.lookup(domain="other.com", live=True, client=cl, token="t")
    assert capped["status"] == "UNAVAILABLE" and len(calls) == 2
    evidence._CACHE.clear(); evidence._live_calls["n"] = 0
