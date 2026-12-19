"""State and report views shared by the FastAPI app and the in-browser (Pyodide) build."""
from __future__ import annotations

import time
from typing import Any

import register
import repair
import scan as scanner
from contracts import DecisionStatus, Disposition, EffectState, StepState, digest, rupees
from tools import Relay


# ====================================================================== state & report
def build_state(relay: Relay, case_id: str) -> dict[str, Any]:
    j = relay.journal
    case = j.case(case_id)
    decisions = j.decisions(case_id)
    goals = {g["goal_id"]: g for g in j.goals(case_id)}
    effects = {e["effect_id"]: e for e in j.effects(case_id)}
    label, n, r = {}, 0, 0
    for d in decisions:
        if d["mode"] == "repair":
            r += 1
            label[d["decision_id"]] = f"R{r}"
        else:
            n += 1
            label[d["decision_id"]] = f"D{n}"
    rows = []
    for d in decisions:
        e = effects.get(d["effect_id"]) if d["effect_id"] else None
        g = goals[d["goal_id"]]
        rows.append({"decision_id": d["decision_id"], "label": label[d["decision_id"]], "seq": d["seq"],
                     "role": d["role"], "verb": d["verb"], "disposition": d["disposition"], "reason": d["reason"],
                     "status": d["status"], "goal_id": d["goal_id"], "request_id": g["request_id"], "alias": g["alias"],
                     "outcome": d["outcome"], "mode": d["mode"], "superseded_by": d["superseded_by"],
                     "effect": {"state": e["claim_state"], "ref": e["external_ref"], "version": e["observed_version"]} if e else None})
    plans = j.plans(case_id)
    latest_plan = repair.plan_view(relay, plans[-1]["plan_id"]) if plans else None
    dest = relay.sandbox.snapshot(case_id)
    latest = scanner.latest_scan(j, case_id)
    all_scans = scanner.scans(j, case_id)
    last_good = next((s for s in reversed(all_scans) if s["complete"]), None)
    orig = [d for d in decisions if d["mode"] != "repair"]
    unresolved = sum(1 for e in effects.values() if e["claim_state"] in (EffectState.UNKNOWN.value, EffectState.CLAIMED.value))
    verified = sum(1 for s in (latest_plan or {}).get("steps", []) if s["state"] == StepState.VERIFIED.value)
    with j.connect() as c:
        handles = c.execute("SELECT COUNT(*) FROM handles WHERE case_id=?", (case_id,)).fetchone()[0]
    b, rev = register.batch_of(j, case_id)
    return {
        "case": {k: case[k] for k in ("case_id", "scenario", "label", "revision", "created_at")},
        "case_rev": case["revision"], "batch_id": b, "register_revision": rev,
        "mode": next((x["mode"] for x in j.runs(case_id) if x["mode"] == "model"), "scripted"),
        "has_run": bool(orig),
        "register": register.requests(j, case_id),
        "facts": j.facts(case_id), "heads": j.heads(case_id),
        "scan": latest, "scans": all_scans, "last_good_scan_at": last_good["ended_at"] if last_good else None,
        "decisions": rows, "labels": label, "edges": j.edges(case_id), "goals": list(goals.values()),
        "corrections": j.corrections(case_id), "incidents": j.incidents(case_id),
        "plan": latest_plan, "destination": dest,
        "instrumented_calls": {"reads": handles, "proposals": len(orig), "destination_writes": dest["writes"]},
        "scorecard": {
            "attempted_decisions": len(orig), "actual_writes": dest["writes"],
            "suppressed_requests": sum(1 for d in orig if d["disposition"] == Disposition.REUSE.value),
            "write_failures": sum(1 for e in effects.values() if e["claim_state"] in ("FAILED", "CONFLICT")),
            "unresolved_effects": unresolved + sum(1 for t in dest["review_tasks"] if t["status"] == "OPEN"),
            "verified_postconditions": verified,
            "stale_decisions": sum(1 for d in decisions if d["status"] == DecisionStatus.STALE.value),
            "correction_to_preview_ms": round(plans[0]["preview_ms"], 1) if plans else None,
            "available": rupees(dest["available_paise"]), "available_paise": dest["available_paise"],
        },
        "events": j.events(case_id)[-60:],
    }


def build_report(relay: Relay, case_id: str) -> dict[str, Any]:
    """Sanitized: no reviewer identities, raw tool-call IDs, handles or credentials."""
    s = build_state(relay, case_id)
    red = lambda v: f"redacted:{digest(v)[:8]}" if v else None  # noqa: E731
    plan = s["plan"]
    rep = (plan or {}).get("report") or {}
    scans = s["scans"]
    return {
        "report": "Relay v2 incident report (sanitized)", "generated_at": time.time(), "case": s["case"],
        "batch_id": s["batch_id"], "register_revision": s["register_revision"],
        "before_scan_id": rep.get("before_scan_id") or (scans[0]["scan_id"] if scans else None),
        "after_scan_id": rep.get("after_scan_id"),
        "scans": [{"scan_id": x["scan_id"], "trigger": x["trigger"], "complete": x["complete"], "counts": x["counts"],
                   "dest_revision": x["dest_revision"]} for x in scans],
        "findings_latest": [{"request_id": f["request_id"], "status": f["status"], "reason": f["reason"],
                             "cause": f["cause_status"]} for f in (s["scan"] or {}).get("findings", [])],
        "scorecard": s["scorecard"],
        "corrections": [{"fact": c["fact_key"], "from": c["from_revision"], "to": c["to_revision"],
                         "reviewer": red(c["reviewer"]), "reason": c["reason"], "evidence_ref": c["evidence_ref"],
                         "affected": len(c["affected"]["nodes"])} for c in s["corrections"]],
        "receipts": [{"label": d["label"], "role": d["role"], "verb": d["verb"], "request_id": d["request_id"],
                      "disposition": d["disposition"], "reason": d["reason"], "status": d["status"],
                      "effect": d["effect"]} for d in s["decisions"]],
        "plan": plan and {"state": plan["state"], "digest": plan["digest"],
                          "steps": [{"action": x["action"], "resource": x["resource"], "state": x["state"],
                                     "expected_version": x["expected_version"]} for x in plan["steps"]],
                          "verified_changes": rep.get("verified_steps"), "outstanding_reviews": rep.get("escalations_open"),
                          "new_destination_writes_this_invocation": rep.get("destination_writes_this_apply"),
                          "new_destination_keys": rep.get("new_destination_keys")},
        "destination_versions": {"revision": s["destination"]["revision"],
                                 "resources": {f"{k}:{r.get('supplier_id') or r.get('po_id') or r.get('hold_id') or r.get('notice_id') or r.get('task_id')}": r["version"]
                                               for k in ("suppliers", "orders", "holds", "notices", "review_tasks")
                                               for r in s["destination"][k]}},
        "notes": ["Simulated destination; no external email, ERP, payment or bank integration.",
                  "A matching destination proves consistency with register R1 only. Contested evidence is escalated.",
                  "Sent notices are never claimed repaired; they stay open for human review."],
    }


