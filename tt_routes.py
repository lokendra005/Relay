"""Time Travel routes, shared by the local FastAPI server (api.py) and the in-browser build
(browser_api.py) so both runtimes expose exactly the same contract. Every route is scoped to one case."""
from __future__ import annotations

from typing import Any, Callable

import repair
import timetravel as tt
from contracts import (ApproveRequest, ExecuteRequest, InvestigateRequest, NotFound, RecoveryPreviewRequest,
                       SimulateRequest)

OPERATOR = "operator"     # bound on the server, never read from a request


def _plan_in_case(relay, cid: str, pid: str) -> None:
    if relay.journal.plan(pid)["case_id"] != cid:
        raise NotFound("plan not in this case")


def evidence_list(relay, body, cid, q=""):
    return tt.evidence_list(relay, cid, q)


def evidence_one(relay, body, cid, key):
    return tt.evidence_detail(relay, cid, key)


def evidence_versions(relay, body, cid, key):
    relay.journal.case(cid)
    return tt.versions(relay, cid, key)


def evidence_deps(relay, body, cid, key):
    relay.journal.case(cid)
    return tt._consumers(relay, cid, key)


def investigate(relay, body, cid):
    b = InvestigateRequest(**body)
    return tt.investigate(relay, cid, b.fact_key, b.name, b.domain, b.company_id, b.live)


def simulate(relay, body, cid):
    b = SimulateRequest(**body)
    return tt.simulate(relay, cid, b.fact_key, b.proposed, b.change_type, b.reason, b.source_ref, b.effective_from,
                       b.expected_revision)


def confirm(relay, body, cid, sid):
    return tt.confirm(relay, cid, sid, reviewer=OPERATOR)


def cancel(relay, body, cid, sid):
    return tt.cancel(relay, cid, sid)


def sims(relay, body, cid):
    relay.journal.case(cid)
    return tt.simulations(relay, cid)


def sim(relay, body, cid, sid):
    return tt.simulation(relay, cid, sid)


def sim_impact(relay, body, cid, sid):
    return tt.impact(relay, cid, sid)


def sim_graph(relay, body, cid, sid):
    return tt.graph(relay, cid, sid)


def sim_diff(relay, body, cid, sid):
    return tt.diff(relay, cid, sid)


def case_graph(relay, body, cid):
    relay.journal.case(cid)
    return tt.graph(relay, cid, None)


def sim_replay(relay, body, cid, sid):
    """Re-run the counterfactual for the same proposal against current state (read-only)."""
    s = tt._sim_row(relay, cid, sid)
    return tt.simulate(relay, cid, s["fact_key"], s["proposed"], s["change_type"], s["reason"], s["source_ref"],
                       s["effective_from"])


def discover(relay, body, cid):
    relay.journal.case(cid)
    return tt.discover(relay, cid, (body or {}).get("simulation_id"))


def recovery_preview(relay, body, cid):
    b = RecoveryPreviewRequest(**body)
    s = tt.simulation(relay, cid, b.simulation_id)
    if not s["plan_id"]:
        raise NotFound("confirm the correction first; an unconfirmed simulation never produces a plan")
    return tt.recovery_view(relay, cid, s["plan_id"])


def recovery_get(relay, body, cid, pid):
    return tt.recovery_view(relay, cid, pid)


def recovery_approve(relay, body, cid, pid):
    _plan_in_case(relay, cid, pid)
    repair.approve(relay, cid, pid, ApproveRequest(**body), actor=OPERATOR)
    return tt.recovery_view(relay, cid, pid)


def recovery_execute(relay, body, cid, pid):
    _plan_in_case(relay, cid, pid)
    out = repair.apply(relay, cid, pid, ExecuteRequest(**body).digest, actor=OPERATOR)
    return {"recovery": tt.recovery_view(relay, cid, pid), "report": out["report"]}


def recovery_refresh(relay, body, cid, pid):
    return tt.refresh_plan(relay, cid, pid)


def recovery_verify(relay, body, cid, pid):
    return tt.verify(relay, cid, pid)


def recovery_outcome(relay, body, cid, pid):
    _plan_in_case(relay, cid, pid)
    return tt.outcome(relay, cid, pid)


def incident_report(relay, body, cid, iid):
    from views import build_report
    inc = next((i for i in relay.journal.incidents(cid) if i["incident_id"] == iid), None)
    if inc is None:
        raise NotFound("unknown incident in this case")
    rep = build_report(relay, cid)
    with relay.journal.connect() as c:
        r = c.execute("SELECT simulation_id, plan_id FROM simulations WHERE case_id=? AND correction_id=?",
                      (cid, inc["correction_id"])).fetchone()
    if r:
        imp = tt.impact(relay, cid, r[0])
        rep["time_travel"] = {"simulation_id": r[0], "fact": imp["fact"], "change_type": imp["change_type"],
                              "previous_value": imp["previous_value"], "proposed_value": imp["proposed_value"],
                              "decisions_examined": imp["decisions_examined"],
                              "affected_decisions": imp["affected_decisions"],
                              "unchanged_decisions": imp["unchanged_decisions"],
                              "missing_actions": imp["missing_actions"], "incorrect_effects": imp["incorrect_effects"],
                              "reserved": imp["reserved"], "potential_exposure": imp["potential_exposure"],
                              "irreversible_effects": imp["irreversible_effects"],
                              "outcome": tt.outcome(relay, cid, r[1]) if r[1] else None}
    rep["incident"] = inc
    return rep


C = "(?P<cid>[^/]+)"
ROUTES: list[tuple[str, str, Callable[..., Any]]] = [
    ("GET", f"/cases/{C}/evidence", evidence_list),
    ("POST", f"/cases/{C}/evidence/investigate", investigate),
    ("GET", f"/cases/{C}/evidence/(?P<key>[^/]+)/versions", evidence_versions),
    ("GET", f"/cases/{C}/evidence/(?P<key>[^/]+)/dependencies", evidence_deps),
    ("GET", f"/cases/{C}/evidence/(?P<key>[^/]+)", evidence_one),
    ("POST", f"/cases/{C}/corrections/simulate", simulate),
    ("POST", f"/cases/{C}/corrections/(?P<sid>[^/]+)/confirm", confirm),
    ("POST", f"/cases/{C}/corrections/(?P<sid>[^/]+)/cancel", cancel),
    ("GET", f"/cases/{C}/simulations", sims),
    ("GET", f"/cases/{C}/simulations/(?P<sid>[^/]+)/impact", sim_impact),
    ("GET", f"/cases/{C}/simulations/(?P<sid>[^/]+)/graph", sim_graph),
    ("GET", f"/cases/{C}/simulations/(?P<sid>[^/]+)/diff", sim_diff),
    ("POST", f"/cases/{C}/simulations/(?P<sid>[^/]+)/replay", sim_replay),
    ("GET", f"/cases/{C}/simulations/(?P<sid>[^/]+)", sim),
    ("POST", f"/cases/{C}/discover", discover),
    ("GET", f"/cases/{C}/graph", case_graph),
    ("POST", f"/cases/{C}/recovery/preview", recovery_preview),
    ("GET", f"/cases/{C}/recovery/(?P<pid>[^/]+)", recovery_get),
    ("POST", f"/cases/{C}/recovery/(?P<pid>[^/]+)/approve", recovery_approve),
    ("POST", f"/cases/{C}/recovery/(?P<pid>[^/]+)/execute", recovery_execute),
    ("POST", f"/cases/{C}/recovery/(?P<pid>[^/]+)/refresh", recovery_refresh),
    ("POST", f"/cases/{C}/recovery/(?P<pid>[^/]+)/verify", recovery_verify),
    ("GET", f"/cases/{C}/recovery/(?P<pid>[^/]+)/outcome", recovery_outcome),
    ("GET", f"/cases/{C}/incidents/(?P<iid>[^/]+)/report", incident_report),
]
