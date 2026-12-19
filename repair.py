"""From a corrected fact to a verified repair.

correct()  append a versioned correction with optimistic concurrency; mark descendants stale.
affected() reverse-dependency traversal over stored outgoing edges, with witness paths.
preview()  pure re-evaluation over a read-only overlay; derive a digest-bound plan. Zero destination writes.
approve()/reject()  bind an operator approval to one immutable snapshot.
apply()    preflight, conditional destination writes, readback, replay-safe; reconciles partial runs.
"""
from __future__ import annotations

import time
from collections import deque
from typing import Any, Optional

from contracts import (ApproveRequest, Conflict, CorrectRequest, DecisionStatus, Denied, Disposition, EdgeKind,
                       EffectState, Invalid, NotFound, PlanState, StepAction, StepState, Stale, canonical, digest,
                       rupees)
from journal import case_lock, loads, new_id
from rules import COMPARED, RULES, normalized
from sandbox import LostAck, WriteFailed
from tools import Relay

ACTION_ORDER = {StepAction.PAUSE_ORDER.value: 0, StepAction.RELEASE_HOLD.value: 1,
                StepAction.REGISTER_SUPPLIER.value: 2, StepAction.ESCALATE_NOTICE.value: 3}


# ====================================================================== traversal
def affected(relay: Relay, case_id: str, node: str, revision: int, changed_fields: set[str]) -> dict[str, Any]:
    """Traverse outgoing edges from (node, revision). Never walks backwards through a parent to its other children."""
    edges = relay.journal.edges(case_id)
    out: dict[tuple[str, int], list[dict]] = {}
    for e in edges:
        out.setdefault((e["src"], e["src_revision"]), []).append(e)
    decisions = {f"dec:{d['decision_id']}": d for d in relay.journal.decisions(case_id)}
    witness: dict[str, list[dict]] = {}
    kinds: dict[str, str] = {}
    issues: list[dict] = []
    q = deque([(node, revision, [], EdgeKind.HARD.value)])
    visited = {(node, revision)}
    while q:
        src, rev, path, kind = q.popleft()
        for e in out.get((src, rev), []):
            # A fact edge only matters if the rule consumed a field that actually changed.
            if src == node and e["field_path"] != "*" and e["field_path"].split(".")[0] not in changed_fields:
                continue
            dst = e["dst"]
            step = {"from": src, "from_revision": rev, "to": dst, "kind": e["kind"], "field": e["field_path"]}
            ekind = EdgeKind.HARD.value if kind == EdgeKind.HARD.value and e["kind"] == EdgeKind.HARD.value \
                else EdgeKind.POSSIBLE.value
            if any(p["from"] == dst for p in path) or dst == node:
                issues.append({"kind": "CYCLE", "path": path + [step]})
                continue
            if dst not in decisions:
                issues.append({"kind": "MISSING_NODE", "node": dst, "path": path + [step]})
                continue
            if (dst, 0) in visited:
                if kinds.get(dst) == EdgeKind.POSSIBLE.value and ekind == EdgeKind.HARD.value:
                    kinds[dst] = ekind
                continue
            visited.add((dst, 0))
            witness[dst] = path + [step]
            kinds[dst] = ekind
            q.append((dst, 0, path + [step], ekind))
    ordered = sorted(witness, key=lambda n: decisions[n]["seq"])
    return {"nodes": [n.split(":", 1)[1] for n in ordered],
            "witness": {n.split(":", 1)[1]: witness[n] for n in ordered},
            "kind": {n.split(":", 1)[1]: kinds[n] for n in ordered}, "issues": issues}


# ====================================================================== correction
def correct(relay: Relay, case_id: str, req: CorrectRequest, actor: str = "operator") -> dict[str, Any]:
    """Operator-only alias correction anchored to a current finding and the frozen register row.
    Appends a new worker-mapping revision. R1 is never changed."""
    import register as reg
    import scan as scanner
    if actor != "operator":
        raise Denied("only the operator can correct a worker mapping", code="NOT_OPERATOR")
    j = relay.journal
    f = scanner.finding(j, req.finding_id)
    if f["case_id"] != case_id:
        raise NotFound("finding not in this case")
    latest = scanner.latest_scan(j, case_id)
    if not latest or latest["scan_id"] != f["scan_id"]:
        raise Conflict("finding is not from the latest scan; check again", code="FINDING_NOT_CURRENT")
    if not latest["complete"]:
        raise Conflict("latest scan is incomplete; repair is blocked", code="INCOMPLETE_SCAN")
    if not f["repairable"]:
        raise Invalid(f"finding is {f['status']} with cause {f['cause_status']}; manual review only",
                      code="NOT_REPAIRABLE")
    row = next((r for r in reg.requests(j, case_id) if r["request_id"] == f["request_id"]), None)
    if row is None or req.evidence_ref != row["source_ref"] or req.new_vendor != row["vendor_id"]:
        raise Invalid("evidence reference must be the register row and match the new vendor", code="EVIDENCE_MISMATCH")
    consumed = (f["explanation"] or {}).get("consumed_alias") or {}
    if consumed.get("fact") != f"alias:{req.alias}":
        raise Invalid("alias is not the mapping the worker consumed for this request", code="ALIAS_MISMATCH")
    out = change_alias(relay, case_id, req.alias, req.expected_alias_rev, {"vendor_id": req.new_vendor},
                       reviewer=actor, reason=req.reason, evidence_ref=req.evidence_ref,
                       finding_id=req.finding_id, scan_id=f["scan_id"])
    return out


def change_alias(relay: Relay, case_id: str, alias: str, expected_rev: int, fields: dict[str, Any], reviewer: str,
                 reason: str, evidence_ref: str, finding_id: Optional[str] = None,
                 scan_id: Optional[str] = None) -> dict[str, Any]:
    """Append a worker-mapping revision with optimistic concurrency, then invalidate hard descendants."""
    j = relay.journal
    key = f"alias:{alias}"
    with case_lock(case_id):
        old = j.fact(case_id, key)
        if old is None:
            raise Invalid(f"unknown alias {alias}", code="UNKNOWN_ALIAS")
        if expected_rev != old["revision"]:
            raise Conflict("mapping was edited by someone else; reload", code="STALE_REVISION",
                           current_revision=old["revision"])
        new_value = dict(old["value"]) | {k: v for k, v in fields.items() if v is not None}
        changed = {k for k in set(old["value"]) | set(new_value) if old["value"].get(k) != new_value.get(k)}
        if not changed:
            raise Invalid("correction changes nothing", code="NO_OP")
        with j.tx() as c:
            rev = j.append_fact(c, case_id, key, new_value, evidence_ref, reviewer, reason,
                                expected_revision=expected_rev)
            c.execute("UPDATE cases SET revision=revision+1 WHERE case_id=?", (case_id,))
        aff = affected(relay, case_id, f"fact:{key}", old["revision"], changed)
        cid = new_id("cor")
        with j.tx() as c:
            for did in aff["nodes"]:
                c.execute("UPDATE decisions SET status=? WHERE decision_id=? AND status=?",
                          (DecisionStatus.STALE.value, did, DecisionStatus.CURRENT.value))
            c.execute("INSERT INTO corrections VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (cid, case_id, key, old["revision"], rev, reviewer, reason, evidence_ref, time.time(),
                       canonical(sorted(changed)), canonical(aff), finding_id, scan_id))
            if aff["nodes"]:
                c.execute("INSERT INTO incidents VALUES (?,?,?,?,?)", (new_id("inc"), case_id, cid, "OPEN", time.time()))
            j.event(c, case_id, "correction", {"correction_id": cid, "fact": key, "from": old["revision"], "to": rev,
                                               "affected": len(aff["nodes"])})
        case_rev = j.case(case_id)["revision"]
    return {"correction_id": cid, "case_rev": case_rev, "fact_key": key, "from_revision": old["revision"],
            "to_revision": rev, "changed_fields": sorted(changed), "affected": aff,
            "finding_id": finding_id, "scan_id": scan_id}


# ====================================================================== preview
def _derive(verb: str, result: dict[str, Any]) -> dict[str, Any]:
    """What a child consumed from this decision, expressed from a (re)computed result."""
    o = result.get("outcome") or {}
    if verb == "ensure_supplier":
        return {"vendor_id": o.get("vendor_id"), "supplier_id": o.get("supplier_id"),
                "eligible": result["disposition"] in ("EXECUTE", "REUSE")}
    if verb == "draft_po":
        return {"po_id": o.get("po_id"), "vendor_id": o.get("vendor_id"), "amount_paise": o.get("amount_paise"),
                "eligible": result["disposition"] == "EXECUTE"}
    return dict(o)


def _existing_as_of(relay: Relay, case_id: str, vendor: str, seq: int) -> Optional[dict[str, Any]]:
    for e in relay.journal.effects(case_id):
        if e["operation_key"] == f"supplier:{vendor}" and e["seq"] < seq and e["claim_state"] == EffectState.APPLIED.value:
            return {"supplier_id": (e["observed"] or {}).get("supplier_id"), "terms": e["payload"]["terms"],
                    "effect_id": e["effect_id"]}
    return None


def reevaluate(relay: Relay, case_id: str, correction: dict[str, Any]) -> dict[str, Any]:
    """Pure re-evaluation in dependency order over a read-only overlay. No model, no destination writes."""
    j = relay.journal
    fact_node = f"fact:{correction['fact_key']}"
    new_fact = j.fact(case_id, correction["fact_key"], correction["to_revision"])["value"]
    aff = correction["affected"]
    recomputed: dict[str, dict[str, Any]] = {}
    rows, uncertain = [], []
    for did in aff["nodes"]:
        d = j.decision(did)
        rule = RULES.get(d["rule_version"])
        rec = d["inputs"] or {}
        values = dict(rec.get("values") or {})
        sources = rec.get("sources") or {}
        problems = []
        if rule is None:
            problems.append("RULE_VERSION_MISSING")
        if not sources:
            problems.append("UNTRACKED_INPUTS")
        if aff["kind"].get(did) == EdgeKind.POSSIBLE.value:
            problems.append("POSSIBLE_INFLUENCE_ONLY")
        for name, src in sources.items():
            if src["node"] == fact_node and src["revision"] == correction["from_revision"]:
                values[name] = new_fact.get(src["field"])
            elif src["node"].startswith("dec:") and src["node"][4:] in recomputed:
                parent = recomputed[src["node"][4:]]
                if name == "existing":
                    continue   # recomputed below from the overlay for the new key
                values[name] = _derive(parent["verb"], parent["result"])
        if d["verb"] == "ensure_supplier" and "vendor_id" in values:
            values["existing"] = _existing_as_of(relay, case_id, values["vendor_id"], d["seq"])
        if problems:
            uncertain.append({"decision_id": did, "problems": problems})
            recomputed[did] = {"verb": d["verb"], "result": {"disposition": "REVIEW", "reason": problems[0],
                                                             "outcome": {}, "op": None}}
            rows.append({"decision_id": did, "seq": d["seq"], "verb": d["verb"], "role": d["role"],
                         "old": normalized({"disposition": d["disposition"], "reason": d["reason"],
                                            "outcome": d["outcome"]}),
                         "new": None, "changed": ["uncertain"], "uncertain": problems})
            continue
        result = rule(values)
        recomputed[did] = {"verb": d["verb"], "result": result}
        old = normalized({"disposition": d["disposition"], "reason": d["reason"], "outcome": d["outcome"]})
        new = normalized(result)
        rows.append({"decision_id": did, "seq": d["seq"], "verb": d["verb"], "role": d["role"], "old": old,
                     "new": new, "changed": [k for k in COMPARED if old.get(k) != new.get(k)], "uncertain": [],
                     "new_op": result.get("op"), "inputs": values})
    return {"rows": rows, "uncertain": uncertain, "issues": aff["issues"]}


def _resource_versions(relay: Relay, case_id: str, resources: list[str]) -> dict[str, Any]:
    return {r: relay.sandbox.read(case_id, r) for r in resources}


def preview(relay: Relay, case_id: str, correction_id: str, scan_id: Optional[str] = None) -> dict[str, Any]:
    import scan as scanner
    j = relay.journal
    t_start = time.time()
    with case_lock(case_id):
        cor = next((c for c in j.corrections(case_id) if c["correction_id"] == correction_id), None)
        if cor is None:
            raise NotFound("unknown correction")
        latest = scanner.latest_scan(j, case_id)
        if scan_id is None and latest:
            scan_id = latest["scan_id"]
        if not latest or latest["scan_id"] != scan_id:
            raise Conflict("evidence is outdated: preview against the latest scan", code="OUTDATED_SCAN")
        if not latest["complete"]:
            raise Conflict("latest scan is incomplete; repair is blocked", code="INCOMPLETE_SCAN")
        if cor["correction_id"] != j.corrections(case_id)[-1]["correction_id"]:
            raise Conflict("a newer correction exists", code="OUTDATED_CORRECTION")
        case = j.case(case_id)
        writes_before = relay.sandbox.snapshot(case_id)["writes"]
        ev = reevaluate(relay, case_id, cor)
        incident = next((i for i in j.incidents(case_id) if i["correction_id"] == correction_id), None)
        incident_id = incident["incident_id"] if incident else None
        decisions = {d["decision_id"]: d for d in j.decisions(case_id)}
        effects = {e["effect_id"]: e for e in j.effects(case_id)}
        steps, unresolved = [], list(ev["uncertain"])
        pause_for: dict[str, str] = {}   # po_id -> step temp id
        for row in ev["rows"]:
            if row["uncertain"] or not row["changed"]:
                continue
            d = decisions[row["decision_id"]]
            eff = effects.get(d["effect_id"]) if d["effect_id"] else None
            applied = eff and eff["claim_state"] == EffectState.APPLIED.value
            new = row["new"]
            if d["verb"] == "draft_po" and applied and new["disposition"] != "EXECUTE":
                res = eff["external_ref"]
                cur = relay.sandbox.read(case_id, res)
                if not cur or cur["status"] != "DRAFT":
                    unresolved.append({"decision_id": d["decision_id"], "problems": ["ORDER_NOT_DRAFT"], "current": cur})
                    continue
                sid = f"s{len(steps)}"
                pause_for[cur["po_id"]] = sid
                steps.append({"tmp": sid, "action": StepAction.PAUSE_ORDER.value, "resource": res,
                              "expected_version": cur["version"], "decision_id": d["decision_id"],
                              "preconditions": {"status": "DRAFT", "vendor_id": cur["vendor_id"], "version": cur["version"]},
                              "before": cur, "desired": {"status": "PAUSED"}, "depends_on": [],
                              "why": f"{new['reason']}: a new draft would be denied"})
            elif d["verb"] == "reserve" and applied and new["disposition"] != "EXECUTE":
                res = eff["external_ref"]
                cur = relay.sandbox.read(case_id, res)
                dep = pause_for.get(cur["po_id"]) if cur else None
                if not cur or cur["status"] != "ACTIVE" or dep is None:
                    unresolved.append({"decision_id": d["decision_id"], "problems": ["HOLD_NOT_RELEASABLE"], "current": cur})
                    continue
                steps.append({"tmp": f"s{len(steps)}", "action": StepAction.RELEASE_HOLD.value, "resource": res,
                              "expected_version": cur["version"], "decision_id": d["decision_id"],
                              "preconditions": {"status": "ACTIVE", "version": cur["version"], "po_id": cur["po_id"],
                                                "amount_paise": cur["amount_paise"], "order_status": "PAUSED"},
                              "before": cur, "desired": {"status": "RELEASED"}, "depends_on": [dep],
                              "why": f"{new['reason']}: no eligible draft remains"})
            elif d["verb"] == "ensure_supplier" and new["disposition"] == "EXECUTE" and new["vendor_id"] != row["old"]["vendor_id"]:
                vendor = new["vendor_id"]
                cur = relay.sandbox.supplier_for_vendor(case_id, vendor)
                prior = effects.get(d["prior_effect_id"]) if d["prior_effect_id"] else None
                steps.append({"tmp": f"s{len(steps)}", "action": StepAction.REGISTER_SUPPLIER.value,
                              "resource": f"vendor:{vendor}", "expected_version": cur["version"] if cur else 0,
                              "decision_id": d["decision_id"],
                              "preconditions": {"absent": cur is None, "keep": prior["external_ref"] if prior else None},
                              "before": cur, "desired": {"vendor_id": vendor, "terms": row["inputs"]["terms"],
                                                         "purchase_approved": 0, "goal_id": d["goal_id"]},
                              "depends_on": [], "why": "Services now maps to a vendor with no supplier record"})
            elif d["verb"] == "simulate_notice" and applied and new["disposition"] != "EXECUTE":
                res = eff["external_ref"]
                cur = relay.sandbox.read(case_id, res)
                steps.append({"tmp": f"s{len(steps)}", "action": StepAction.ESCALATE_NOTICE.value, "resource": res,
                              "expected_version": cur["version"] if cur else 0, "decision_id": d["decision_id"],
                              "preconditions": {"status": "SENT"}, "before": cur,
                              "desired": {"notice_status": "SENT", "review_task": "OPEN"}, "depends_on": [],
                              "why": "notice already sent in the sandbox; it cannot be unsent"})
        steps.sort(key=lambda s: (ACTION_ORDER[s["action"]], decisions[s["decision_id"]]["seq"]))
        # Unaffected decisions are controls: capture their destination versions.
        aff_ids = set(cor["affected"]["nodes"])
        controls = []
        for d in sorted(decisions.values(), key=lambda x: x["seq"]):
            if d["decision_id"] in aff_ids or d["repair_step"]:
                continue
            e = effects.get(d["effect_id"]) if d["effect_id"] else None
            ref = e["external_ref"] if e else None
            controls.append({"decision_id": d["decision_id"], "seq": d["seq"], "verb": d["verb"], "role": d["role"],
                             "disposition": d["disposition"], "resource": ref,
                             "version": (relay.sandbox.read(case_id, ref) or {}).get("version") if ref else None,
                             "why": "no path from the corrected fact"})
        heads = j.heads(case_id)
        policy = {k: j.fact(case_id, k)["value"] for k in heads if k.startswith("policy:")}
        # Current-policy check, separate from historical re-evaluation.
        policy_notes = []
        for s in steps:
            if s["action"] == StepAction.REGISTER_SUPPLIER.value:
                v = s["desired"]["vendor_id"]
                if not any(v in p.get("approved_vendors", []) for p in policy.values()):
                    policy_notes.append(f"{v} lacks purchase approval: no replacement order until a separate approval")
        blockers = [{"decision_id": u["decision_id"], "problems": u["problems"]} for u in unresolved] + \
            [{"issue": i["kind"]} for i in ev["issues"]]
        escalations = [{"resource": s["resource"], "why": s["why"]} for s in steps
                       if s["action"] == StepAction.ESCALATE_NOTICE.value]
        snapshot = {"case_id": case_id, "revision": case["revision"], "heads": heads, "policy": policy,
                    "scan_id": scan_id, "register_revision": latest["register_revision"],
                    "correction_id": correction_id, "incident_id": incident_id,
                    "steps": [{k: s[k] for k in ("tmp", "action", "resource", "expected_version", "preconditions",
                                                 "before", "desired", "depends_on", "decision_id")} for s in steps],
                    "witness": cor["affected"]["witness"],
                    "controls": [{"resource": c["resource"], "version": c["version"]} for c in controls if c["resource"]]}
        dg = digest(snapshot)
        plan_id = new_id("plan")
        writes_after = relay.sandbox.snapshot(case_id)["writes"]
        assert writes_after == writes_before, "preview must make zero destination writes"
        elapsed_ms = (time.time() - cor["at"]) * 1000
        view = {"plan_id": plan_id, "digest": dg, "revision": case["revision"], "case_rev": case["revision"],
                "scan_id": scan_id, "blockers": blockers, "escalations": escalations, "rows": ev["rows"],
                "unresolved": unresolved, "issues": ev["issues"], "controls": controls, "policy_notes": policy_notes,
                "destination_writes": writes_after - writes_before, "correction": cor, "snapshot": snapshot,
                "compute_ms": round((time.time() - t_start) * 1000, 1), "correction_to_preview_ms": round(elapsed_ms, 1)}
        with j.tx() as c:
            c.execute("INSERT INTO plans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                      (plan_id, case_id, correction_id, case["revision"], dg, canonical(view), PlanState.PREVIEWED.value,
                       None, None, None, time.time(), None, None, elapsed_ms))
            for i, s in enumerate(steps):
                akey = digest({"incident": incident_id, "action": s["action"], "resource": s["resource"],
                               "expected_version": s["expected_version"]})[:24]
                c.execute("INSERT INTO steps VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                          (f"{plan_id}:{s['tmp']}", plan_id, i, s["action"], s["resource"], s["expected_version"],
                           canonical(s["preconditions"] | {"depends_on": [f"{plan_id}:{x}" for x in s["depends_on"]]}),
                           canonical(s["desired"] | {"before": s["before"], "why": s["why"]}), akey,
                           StepState.PENDING.value, None, s["decision_id"]))
            j.event(c, case_id, "preview", {"plan_id": plan_id, "steps": len(steps), "digest": dg[:12]})
    return plan_view(relay, plan_id)


def plan_view(relay: Relay, plan_id: str) -> dict[str, Any]:
    p = relay.journal.plan(plan_id)
    view = dict(p["snapshot"])
    view.update({"plan_id": plan_id, "state": p["state"], "digest": p["digest"], "approved_by": p["approved_by"],
                 "approval_reason": p["approval_reason"], "report": p["report"], "apply_count": p["apply_count"],
                 "steps": relay.journal.steps(plan_id)})
    return view


# ====================================================================== approval
def _stale_reasons(relay: Relay, plan: dict[str, Any]) -> list[str]:
    j = relay.journal
    snap = plan["snapshot"]["snapshot"]
    case = j.case(plan["case_id"])
    reasons = []
    if case["revision"] != snap["revision"]:
        reasons.append(f"case revision changed {snap['revision']} -> {case['revision']}")
    if j.heads(plan["case_id"]) != snap["heads"]:
        reasons.append("a fact or policy head changed")
    steps = {s["step_id"]: s for s in j.steps(plan["plan_id"])}
    for s in steps.values():
        if s["state"] in (StepState.VERIFIED.value, StepState.OPEN_REVIEW.value):
            continue  # reconciled separately: expected changes from our own steps are not independent edits
        cur = _read_step_resource(relay, plan["case_id"], s)
        if s["action"] == StepAction.REGISTER_SUPPLIER.value:
            if (cur is not None) != (not s["preconditions"]["absent"]):
                reasons.append(f"{s['resource']} appeared or disappeared outside Relay")
            continue
        before = s["desired"]["before"]
        if cur is None or cur.get("version") != s["expected_version"] or any(
                cur.get(k) != before.get(k) for k in ("status", "amount_paise", "vendor_id", "po_id") if k in before):
            reasons.append(f"{s['resource']} changed outside Relay (v{s['expected_version']} -> "
                           f"v{(cur or {}).get('version')}, status {(cur or {}).get('status')})")
    return reasons


def _read_step_resource(relay: Relay, case_id: str, s: dict) -> Optional[dict]:
    if s["resource"].startswith("vendor:"):
        return relay.sandbox.supplier_for_vendor(case_id, s["resource"].split(":", 1)[1])
    return relay.sandbox.read(case_id, s["resource"])


def approve(relay: Relay, case_id: str, plan_id: str, req: ApproveRequest, actor: str = "operator") -> dict[str, Any]:
    j = relay.journal
    with case_lock(case_id):
        p = j.plan(plan_id)
        if p["case_id"] != case_id:
            raise Denied("plan belongs to another case")
        if p["state"] != PlanState.PREVIEWED.value:
            raise Conflict(f"plan is {p['state']}", code="PLAN_STATE")
        if req.decision == "reject":
            with j.tx() as c:
                c.execute("UPDATE plans SET state=?, approved_by=?, approval_reason=?, approved_at=? WHERE plan_id=?",
                          (PlanState.REJECTED.value, actor, req.reason, time.time(), plan_id))
                j.event(c, case_id, "rejected", {"plan_id": plan_id})
            return plan_view(relay, plan_id)
        if req.decision == "reject":
            pass
        elif req.digest != p["digest"] or req.case_rev != p["revision"]:
            raise Stale("approval does not match the previewed snapshot", code="STALE_PLAN")
        reasons = _stale_reasons(relay, p)
        if reasons:
            with j.tx() as c:
                c.execute("UPDATE plans SET state=? WHERE plan_id=?", (PlanState.STALE.value, plan_id))
            raise Stale("plan is stale; preview again", code="STALE_PLAN", reasons=reasons)
        with j.tx() as c:
            c.execute("UPDATE plans SET state=?, approved_by=?, approval_reason=?, approved_digest=?, approved_at=? "
                      "WHERE plan_id=?", (PlanState.APPROVED.value, actor, req.reason, req.digest, time.time(), plan_id))
            j.event(c, case_id, "approved", {"plan_id": plan_id, "digest": req.digest[:12]})
    return plan_view(relay, plan_id)


def reject(relay: Relay, case_id: str, plan_id: str, reason: str) -> dict[str, Any]:
    j = relay.journal
    with case_lock(case_id):
        p = j.plan(plan_id)
        if p["state"] not in (PlanState.PREVIEWED.value, PlanState.APPROVED.value):
            raise Conflict(f"plan is {p['state']}", code="PLAN_STATE")
        with j.tx() as c:
            c.execute("UPDATE plans SET state=?, approval_reason=? WHERE plan_id=?",
                      (PlanState.REJECTED.value, reason, plan_id))
            j.event(c, case_id, "rejected", {"plan_id": plan_id})
    return plan_view(relay, plan_id)


# ====================================================================== apply
def apply(relay: Relay, case_id: str, plan_id: str, digest_in: Optional[str] = None,
          actor: str = "operator") -> dict[str, Any]:
    j = relay.journal
    with case_lock(case_id):
        p = j.plan(plan_id)
        if p["case_id"] != case_id:
            raise Denied("plan belongs to another case")
        writes_before = relay.sandbox.snapshot(case_id)["writes"]
        keys_before, rev_before = relay.sandbox.key_count(case_id)
        if p["state"] in (PlanState.VERIFIED.value, PlanState.VERIFIED_WITH_REVIEW.value):
            # Repeat of a finished plan: return the recorded report, re-verify by reading, write nothing.
            report = dict(p["report"])
            check = _verify_all(relay, case_id, p)
            keys_after, rev_after = relay.sandbox.key_count(case_id)
            report["replay"] = {"additional_effects": keys_after - keys_before,
                                "new_destination_keys": keys_after - keys_before,
                                "destination_revision_before": rev_before, "destination_revision_after": rev_after,
                                "new_versions": rev_after - rev_before,
                                "postconditions_still_hold": check["ok"], "at": time.time(),
                                "destination_writes_total": relay.sandbox.snapshot(case_id)["writes"]}
            with j.tx() as c:
                c.execute("UPDATE plans SET apply_count=apply_count+1 WHERE plan_id=?", (plan_id,))
                j.event(c, case_id, "replay", {"plan_id": plan_id, "additional_effects": report["replay"]["additional_effects"],
                                               "new_versions": report["replay"]["new_versions"],
                                               "postconditions_still_hold": report["replay"]["postconditions_still_hold"]})
            return {"plan": plan_view(relay, plan_id), "report": report}
        if actor != "operator":
            raise Denied("only the operator can apply a recovery")
        if p["state"] not in (PlanState.APPROVED.value, PlanState.PARTIAL.value):
            raise Denied(f"plan is {p['state']}; an approved snapshot is required", code="NOT_APPROVED")
        if p["approved_digest"] != p["digest"] or (digest_in and digest_in != p["digest"]):
            raise Stale("approval is bound to a different snapshot", code="STALE_PLAN")
        # ---- reconcile steps that already ran, then preflight untouched resources
        steps = j.steps(plan_id)
        recon = _reconcile_steps(relay, case_id, p, steps)
        if recon["blocked"]:
            _set_plan(relay, plan_id, PlanState.PARTIAL)
            raise Conflict("a completed step no longer holds; human review needed", code="RECONCILE_FAILED",
                           details=recon["blocked"])
        reasons = _stale_reasons(relay, p)
        if reasons:
            done = any(s["state"] == StepState.VERIFIED.value for s in j.steps(plan_id))
            _set_plan(relay, plan_id, PlanState.PARTIAL if done else PlanState.STALE)
            raise Stale("independent change detected; nothing applied", code="STALE_PLAN", reasons=reasons)
        _set_plan(relay, plan_id, PlanState.APPLYING)
        steps = j.steps(plan_id)
        state_by_id = {s["step_id"]: s["state"] for s in steps}
        for s in steps:
            if s["state"] in (StepState.VERIFIED.value, StepState.OPEN_REVIEW.value):
                continue
            deps = s["preconditions"].get("depends_on", [])
            if any(state_by_id.get(d) != StepState.VERIFIED.value for d in deps):
                _step(relay, s["step_id"], StepState.BLOCKED, {"why": "a step it depends on is not verified"})
                _set_plan(relay, plan_id, PlanState.PARTIAL)
                break
            ok = _run_step(relay, case_id, p, s)
            state_by_id[s["step_id"]] = j.steps(plan_id)[s["ord"]]["state"]
            if not ok:
                _set_plan(relay, plan_id, PlanState.PARTIAL)
                break
        else:
            import scan as scanner
            check = _verify_all(relay, case_id, p)
            steps = j.steps(plan_id)
            review = any(s["state"] == StepState.OPEN_REVIEW.value for s in steps)
            fresh = scanner.run_scan(j, relay.sandbox, case_id, trigger="post_repair")
            scan_ok = fresh["complete"] and fresh["counts"]["verified"] == fresh["counts"]["requests"]
            final = PlanState.VERIFIED_WITH_REVIEW if review else PlanState.VERIFIED
            if not check["ok"] or not scan_ok:
                final = PlanState.PARTIAL
            report = _report(relay, case_id, p, steps, check, writes_before)
            report.update({"before_scan_id": p["snapshot"]["snapshot"]["scan_id"], "after_scan_id": fresh["scan_id"],
                           "after_scan_counts": fresh["counts"], "after_scan_complete": fresh["complete"],
                           "new_destination_keys": relay.sandbox.key_count(case_id)[0] - keys_before,
                           "blocker": None if scan_ok else "fresh independent scan did not verify every request"})
            with j.tx() as c:
                c.execute("UPDATE plans SET state=?, report=?, apply_count=apply_count+1 WHERE plan_id=?",
                          (final.value, canonical(report), plan_id))
                c.execute("UPDATE incidents SET status=? WHERE incident_id=?",
                          ("OPEN" if final == PlanState.PARTIAL else "REVIEW_OPEN" if review else "RESOLVED",
                           p["snapshot"]["snapshot"]["incident_id"]))
                j.event(c, case_id, "applied", {"plan_id": plan_id, "state": final.value})
            return {"plan": plan_view(relay, plan_id), "report": report}
        steps = j.steps(plan_id)
        report = _report(relay, case_id, p, steps, {"ok": False, "checks": []}, writes_before)
        with j.tx() as c:
            c.execute("UPDATE plans SET report=?, apply_count=apply_count+1 WHERE plan_id=?", (canonical(report), plan_id))
        return {"plan": plan_view(relay, plan_id), "report": report}


def _set_plan(relay: Relay, plan_id: str, state: PlanState) -> None:
    with relay.journal.tx() as c:
        c.execute("UPDATE plans SET state=? WHERE plan_id=?", (state.value, plan_id))


def _step(relay: Relay, step_id: str, state: StepState, verification: dict[str, Any]) -> None:
    with relay.journal.tx() as c:
        c.execute("UPDATE steps SET state=?, verification=? WHERE step_id=?", (state.value, canonical(verification), step_id))


def _payload(s: dict, case_id: str, incident_id: str) -> tuple[str, str, dict]:
    """(op, op_key, payload) for a step. Keys derive from incident, transition, resource and expected version."""
    a = s["action"]
    pre, des = s["preconditions"], s["desired"]
    if a == StepAction.PAUSE_ORDER.value:
        return "pause_order", f"{case_id}|repair|{s['action_key']}", {
            "po_id": s["resource"].split(":", 1)[1], "expected_version": s["expected_version"],
            "expected_vendor": pre["vendor_id"]}
    if a == StepAction.RELEASE_HOLD.value:
        return "release_hold", f"{case_id}|repair|{s['action_key']}", {
            "hold_id": s["resource"].split(":", 1)[1], "expected_version": s["expected_version"],
            "po_id": pre["po_id"], "amount_paise": pre["amount_paise"]}
    if a == StepAction.REGISTER_SUPPLIER.value:
        # Normal onboarding business key: case + verified vendor ID.
        return "create_supplier", f"{case_id}|supplier:{des['vendor_id']}", {
            "vendor_id": des["vendor_id"], "terms": des["terms"]}
    return "create_review_task", f"{case_id}|repair|{s['action_key']}", {
        "notice_id": s["resource"].split(":", 1)[1], "incident_id": incident_id}


def _postcondition(relay: Relay, case_id: str, s: dict, resp: Optional[dict] = None) -> dict[str, Any]:
    """Independently read the destination and check the desired state."""
    a, des, pre = s["action"], s["desired"], s["preconditions"]
    if a == StepAction.PAUSE_ORDER.value:
        cur = relay.sandbox.read(case_id, s["resource"])
        ok = bool(cur) and cur["status"] == "PAUSED" and cur["version"] == s["expected_version"] + 1 \
            and cur["vendor_id"] == pre["vendor_id"]
        return {"ok": ok, "readback": cur}
    if a == StepAction.RELEASE_HOLD.value:
        cur = relay.sandbox.read(case_id, s["resource"])
        avail = relay.sandbox.available(case_id)
        ok = bool(cur) and cur["status"] == "RELEASED" and cur["version"] == s["expected_version"] + 1 \
            and cur["amount_paise"] == pre["amount_paise"]
        return {"ok": ok, "readback": cur, "available_paise": avail, "available": rupees(avail)}
    if a == StepAction.REGISTER_SUPPLIER.value:
        cur = relay.sandbox.supplier_for_vendor(case_id, des["vendor_id"])
        keep = relay.sandbox.read(case_id, pre["keep"]) if pre.get("keep") else None
        ok = bool(cur) and cur["purchase_approved"] == 0 and cur["terms"] == des["terms"] and \
            (pre.get("keep") is None or (keep is not None))
        return {"ok": ok, "readback": cur, "preserved": keep}
    notice = relay.sandbox.read(case_id, s["resource"])
    task = relay.sandbox.read(case_id, f"review:{resp['task_id']}") if resp and resp.get("task_id") else None
    if task is None:
        with relay.sandbox.connect() as c:
            r = c.execute("SELECT * FROM review_tasks WHERE case_id=? AND notice_id=?",
                          (case_id, s["resource"].split(":", 1)[1])).fetchone()
            task = dict(r) if r else None
    ok = bool(notice) and notice["status"] == "SENT" and bool(task) and task["status"] == "OPEN"
    return {"ok": ok, "readback": notice, "review_task": task}


def _run_step(relay: Relay, case_id: str, plan: dict, s: dict) -> bool:
    incident_id = plan["snapshot"]["snapshot"]["incident_id"]
    op, key, payload = _payload(s, case_id, incident_id)
    if s["action"] == StepAction.RELEASE_HOLD.value:
        # Verify the paused order and the active hold together before releasing.
        order = relay.sandbox.read(case_id, f"order:{s['preconditions']['po_id']}")
        hold = relay.sandbox.read(case_id, s["resource"])
        if not order or order["status"] != "PAUSED" or not hold or hold["status"] != "ACTIVE":
            _step(relay, s["step_id"], StepState.BLOCKED, {"why": "pause not verified or hold not active",
                                                            "order": order, "hold": hold})
            return False
    with relay.journal.tx() as c:
        c.execute("UPDATE steps SET state=? WHERE step_id=?", (StepState.DISPATCHED.value, s["step_id"]))
    try:
        resp = relay.sandbox.apply(case_id, key, op, payload)
    except LostAck:
        _step(relay, s["step_id"], StepState.UNKNOWN, {"why": "acknowledgement lost; reconcile from destination",
                                                        "op_key": key})
        return False
    except (Conflict, WriteFailed) as e:
        _step(relay, s["step_id"], StepState.BLOCKED, {"why": str(e), **getattr(e, "detail", {})})
        return False
    post = _postcondition(relay, case_id, s, resp)
    post["op_key"] = key
    post["replayed_receipt"] = resp.get("replay", False)
    if not post["ok"]:
        _step(relay, s["step_id"], StepState.BLOCKED, post | {"why": "readback did not show the desired state"})
        return False
    final = StepState.OPEN_REVIEW if s["action"] == StepAction.ESCALATE_NOTICE.value else StepState.VERIFIED
    _step(relay, s["step_id"], final, post)
    _journal_after_step(relay, case_id, plan, s, post, key, payload)
    return True


def _journal_after_step(relay: Relay, case_id: str, plan: dict, s: dict, post: dict, key: str, payload: dict) -> None:
    """Record the repair in Relay: supersede/remediate decisions, link G2's replacement fulfilment."""
    j = relay.journal
    did = s["decision_id"]
    with j.tx() as c:
        if s["action"] == StepAction.REGISTER_SUPPLIER.value:
            d = j._dec(c.execute("SELECT * FROM decisions WHERE decision_id=?", (did,)).fetchone())
            if d["status"] == DecisionStatus.SUPERSEDED.value:
                return
            new_did = new_id("dec")
            seq = j.next_seq(c, "seq")
            eff_id = new_id("eff")
            sup = post["readback"]
            biz_key = key.split("|", 1)[1]
            exists = c.execute("SELECT effect_id FROM effects WHERE case_id=? AND operation_key=?",
                               (case_id, biz_key)).fetchone()
            if exists:
                eff_id = exists[0]
            else:
                c.execute("INSERT INTO effects VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                          (eff_id, case_id, biz_key, "create_supplier", canonical(payload), digest(payload),
                           EffectState.APPLIED.value, f"supplier:{sup['supplier_id']}", canonical(sup), sup["version"],
                           new_did, j.next_seq(c, "seq")))
            cor = c.execute("SELECT * FROM corrections WHERE correction_id=?",
                            (plan["correction_id"],)).fetchone()
            outcome = {"vendor_id": sup["vendor_id"], "supplier_id": sup["supplier_id"], "eligible": True,
                       "effect": "create_supplier"}
            inputs = {"values": {"vendor_id": sup["vendor_id"], "terms": sup["terms"]},
                      "sources": {"vendor_id": {"node": f"fact:{cor['fact_key']}", "revision": cor["to_revision"],
                                                "field": "vendor_id"}}}
            c.execute("INSERT INTO decisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (new_did, seq, case_id, d["goal_id"], d["run_id"], new_id("att"), None, "operator",
                       "ensure_supplier", canonical({"terms": sup["terms"]}), canonical(inputs), "ensure_supplier.v1",
                       None, Disposition.EXECUTE.value, "REPAIR_REGISTER", eff_id, None, canonical(outcome),
                       DecisionStatus.CURRENT.value, None, "repair", "repair.v1",
                       canonical({"handles": [], "reason_code": "REVIEWED_REPAIR"}), s["step_id"], time.time()))
            c.execute("INSERT INTO edges (case_id, src, src_revision, dst, kind, field_path) VALUES (?,?,?,?,?,?)",
                      (case_id, f"fact:{cor['fact_key']}", cor["to_revision"], f"dec:{new_did}", "hard", "vendor_id"))
            c.execute("INSERT INTO edges (case_id, src, src_revision, dst, kind, field_path) VALUES (?,?,?,?,?,?)",
                      (case_id, f"step:{s['step_id']}", 0, f"dec:{new_did}", "hard", "repair"))
            c.execute("UPDATE decisions SET status=?, superseded_by=? WHERE decision_id=?",
                      (DecisionStatus.SUPERSEDED.value, new_did, did))
            c.execute("UPDATE goals SET status='FULFILLED' WHERE goal_id=?", (d["goal_id"],))
        elif s["action"] in (StepAction.PAUSE_ORDER.value, StepAction.RELEASE_HOLD.value):
            c.execute("UPDATE decisions SET status=?, repair_step=COALESCE(repair_step, ?) WHERE decision_id=?",
                      (DecisionStatus.REMEDIATED.value, None, did))
            eff = c.execute("SELECT effect_id FROM decisions WHERE decision_id=?", (did,)).fetchone()[0]
            c.execute("UPDATE effects SET observed=?, observed_version=? WHERE effect_id=?",
                      (canonical(post["readback"]), post["readback"]["version"], eff))
        else:
            c.execute("UPDATE decisions SET status=? WHERE decision_id=?", (DecisionStatus.ESCALATED.value, did))
        j.event(c, case_id, "step_verified", {"step_id": s["step_id"], "action": s["action"]})
        rb = post.get("readback") or {}
        j.event(c, case_id, "RECOVERY_STEP_VERIFIED", {"step_id": s["step_id"], "action": s["action"],
                                                      "resource": s["resource"], "status": rb.get("status"),
                                                      "version": rb.get("version"), "supplier_id": rb.get("supplier_id"),
                                                      "available_paise": post.get("available_paise"),
                                                      "review_task": (post.get("review_task") or {}).get("task_id")})


def _reconcile_steps(relay: Relay, case_id: str, plan: dict, steps: list[dict]) -> dict[str, Any]:
    """Before touching anything: prove finished steps still hold; resolve UNKNOWN steps from the destination receipt."""
    blocked = []
    incident_id = plan["snapshot"]["snapshot"]["incident_id"]
    for s in steps:
        if s["state"] in (StepState.VERIFIED.value, StepState.OPEN_REVIEW.value):
            post = _postcondition(relay, case_id, s)
            if not post["ok"]:
                blocked.append({"step_id": s["step_id"], "why": "verified step no longer holds", "readback": post})
        elif s["state"] in (StepState.UNKNOWN.value, StepState.DISPATCHED.value):
            op, key, payload = _payload(s, case_id, incident_id)
            proof = relay.sandbox.applied(key)
            if proof is None:
                # The sandbox stores key and mutation atomically: no receipt means not applied.
                _step(relay, s["step_id"], StepState.PENDING, {"why": "no destination receipt; safe to dispatch once",
                                                                "reconciled": True})
                continue
            if proof["payload_digest"] != digest(payload):
                blocked.append({"step_id": s["step_id"], "why": "receipt payload mismatch"})
                continue
            post = _postcondition(relay, case_id, s, proof["response"])
            if post["ok"]:
                final = StepState.OPEN_REVIEW if s["action"] == StepAction.ESCALATE_NOTICE.value else StepState.VERIFIED
                _step(relay, s["step_id"], final, post | {"reconciled": True, "op_key": key})
                _journal_after_step(relay, case_id, plan, s, post, key, payload)
            else:
                blocked.append({"step_id": s["step_id"], "why": "receipt present but state differs", "readback": post})
    return {"blocked": blocked}


def _verify_all(relay: Relay, case_id: str, plan: dict) -> dict[str, Any]:
    checks = []
    for s in relay.journal.steps(plan["plan_id"]):
        post = _postcondition(relay, case_id, s)
        checks.append({"step_id": s["step_id"], "action": s["action"], "resource": s["resource"], "ok": post["ok"],
                       "readback": post.get("readback")})
    for ctl in plan["snapshot"]["snapshot"]["controls"]:
        cur = relay.sandbox.read(case_id, ctl["resource"])
        checks.append({"control": ctl["resource"], "expected_version": ctl["version"],
                       "version": (cur or {}).get("version"), "status": (cur or {}).get("status"),
                       "ok": bool(cur) and cur["version"] == ctl["version"]})
    return {"ok": all(c["ok"] for c in checks), "checks": checks}


def _report(relay: Relay, case_id: str, plan: dict, steps: list[dict], check: dict, writes_before: int) -> dict[str, Any]:
    snap = relay.sandbox.snapshot(case_id)
    return {"report_id": new_id("rpt"), "plan_id": plan["plan_id"], "digest": plan["digest"],
            "verified_steps": sum(1 for s in steps if s["state"] == StepState.VERIFIED.value),
            "repair_steps": sum(1 for s in steps if s["action"] != StepAction.ESCALATE_NOTICE.value),
            "escalations_open": sum(1 for s in steps if s["state"] == StepState.OPEN_REVIEW.value),
            "unknown_steps": sum(1 for s in steps if s["state"] == StepState.UNKNOWN.value),
            "blocked_steps": sum(1 for s in steps if s["state"] == StepState.BLOCKED.value),
            "steps": [{"step_id": s["step_id"], "action": s["action"], "resource": s["resource"], "state": s["state"],
                       "verification": s["verification"]} for s in steps],
            "checks": check["checks"], "postconditions_ok": check["ok"],
            "available_paise": snap["available_paise"], "available": rupees(snap["available_paise"]),
            "destination_writes_this_apply": snap["writes"] - writes_before, "destination_writes_total": snap["writes"],
            "at": time.time()}
