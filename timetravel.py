"""Time Travel for AI agents: "If the agent had known this earlier, what would have happened?"

Built on the existing engine, not beside it:
  facts/heads          -> versioned evidence registry (+ evidence_meta for type, temporal range, change type)
  edges + affected()   -> version-aware dependency traversal with witness paths (reused as is)
  RULES[rule_version]  -> the recorded deterministic rule re-run over a read-only overlay
  repair.preview/apply -> selective recovery, digest-bound approval, readback, replay-safe keys
  scan.run_scan        -> independent verification against the approved register

Two-stage corrections: simulate() never commits a fact and never writes to the destination;
confirm() appends a new evidence version (the original is preserved), marks only temporally
applicable decisions stale and asks the repair engine for a plan. Assessments live in their own
table; recorded decisions and receipts are never rewritten.
"""
from __future__ import annotations

import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any, Optional

import register
import repair
import scan as scanner
from contracts import (Conflict, DecisionStatus, EffectState, Invalid, NotFound, PlanState, StepAction, StepState,
                       canonical, digest, rupees)
from journal import case_lock, loads, new_id
from rules import COMPARED, RULES, normalized
from tools import Relay

WORKSPACE = "local"     # single trusted local workspace; every query is also scoped by case

CHANGE_TYPES = ("HISTORICAL_CORRECTION", "NEW_INFORMATION", "POLICY_CHANGE", "DISPUTED_EVIDENCE")
RETROACTIVE = {"HISTORICAL_CORRECTION", "DISPUTED_EVIDENCE"}   # applies to every past consumer

SCHEMA = """
CREATE TABLE IF NOT EXISTS evidence_meta (case_id TEXT, fact_key TEXT, revision INTEGER, workspace_id TEXT,
  entity_id TEXT, fact_type TEXT, effective_from REAL, effective_until REAL, change_type TEXT,
  verification_status TEXT, supersedes_version INTEGER, recorded_at REAL, PRIMARY KEY (case_id, fact_key, revision));
CREATE TABLE IF NOT EXISTS simulations (simulation_id TEXT PRIMARY KEY, case_id TEXT, workspace_id TEXT, fact_key TEXT,
  base_revision INTEGER, proposed TEXT, change_type TEXT, effective_from REAL, reason TEXT, source_ref TEXT,
  status TEXT, result TEXT, created_at REAL, decided_at REAL, correction_id TEXT, plan_id TEXT);
CREATE INDEX IF NOT EXISTS simulations_case ON simulations (case_id, created_at);
CREATE TABLE IF NOT EXISTS assessments (simulation_id TEXT, decision_id TEXT, state TEXT, replay_class TEXT,
  detail TEXT, PRIMARY KEY (simulation_id, decision_id));
CREATE TABLE IF NOT EXISTS external_evidence (evidence_id TEXT PRIMARY KEY, case_id TEXT, fact_key TEXT, source TEXT,
  label TEXT, query TEXT, status TEXT, candidates TEXT, retrieved_at REAL, comparison TEXT);
"""


def ensure_schema(relay: Relay) -> None:
    with relay.journal.connect() as c:
        c.executescript(SCHEMA)


# ====================================================================== evidence registry
def _type_of(key: str) -> tuple[str, str, str]:
    """(fact_type, entity_id, default verification) from the fact key namespace."""
    ns, _, name = key.partition(":")
    if ns == "alias":
        return "VENDOR_MAPPING", f"entity:{name}", "UNVERIFIED"      # worker-maintained lookup table
    if ns == "policy":
        return "PURCHASE_ELIGIBILITY", f"policy:{name}", "APPROVED"
    return "BUSINESS_RULE", key, "UNVERIFIED"


def _parse_time(v: Any) -> Optional[float]:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        raise Invalid("effective_from must be an ISO date or epoch seconds", code="INVALID_DATE")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def versions(relay: Relay, case_id: str, key: str) -> list[dict[str, Any]]:
    """Every recorded version of one fact with its metadata. Original rows are never rewritten;
    effective_until is derived from the next non-retroactive version."""
    ensure_schema(relay)
    j = relay.journal
    rows = [f for f in j.facts(case_id) if f["fact_key"] == key]
    if not rows:
        raise NotFound(f"unknown evidence {key}")
    with j.connect() as c:
        meta = {r["revision"]: dict(r) for r in c.execute(
            "SELECT * FROM evidence_meta WHERE case_id=? AND fact_key=?", (case_id, key))}
    ftype, entity, default_ver = _type_of(key)
    out = []
    for f in rows:
        m = meta.get(f["revision"])
        if m is None:   # imported or corrected before Time Travel existed: derive, never invent
            m = {"fact_type": ftype, "entity_id": entity, "effective_from": None, "effective_until": None,
                 "change_type": "ORIGINAL" if f["revision"] == 1 else "HISTORICAL_CORRECTION",
                 "verification_status": default_ver if f["revision"] == 1 else "CONFIRMED",
                 "supersedes_version": f["revision"] - 1 or None, "recorded_at": f["observed_at"],
                 "workspace_id": WORKSPACE, "derived_meta": True}
        out.append({"id": key, "workspace_id": WORKSPACE, "entity_id": m["entity_id"], "fact_type": m["fact_type"],
                    "fact_key": key, "version": f["revision"], "value": f["value"], "source": f["reviewer"],
                    "source_reference": f["source_ref"], "reason": f["reason"], "recorded_at": f["observed_at"],
                    "effective_from": m["effective_from"], "effective_until": m["effective_until"],
                    "supersedes_version": m["supersedes_version"], "change_type": m["change_type"],
                    "verification_status": m["verification_status"], "is_head": False,
                    "derived_meta": bool(m.get("derived_meta"))})
    heads = j.heads(case_id)
    for i, v in enumerate(out):
        v["is_head"] = heads.get(key) == v["version"]
        nxt = out[i + 1] if i + 1 < len(out) else None
        if v["effective_until"] is None and nxt and nxt["change_type"] in ("NEW_INFORMATION", "POLICY_CHANGE"):
            v["effective_until"] = nxt["effective_from"]
    return out


def _consumers(relay: Relay, case_id: str, key: str) -> list[dict[str, Any]]:
    """Recorded edges out of any version of this fact: who consumed which version, through which field."""
    j = relay.journal
    decs = {f"dec:{d['decision_id']}": d for d in j.decisions(case_id)}
    out = []
    with j.connect() as c:
        rows = c.execute("SELECT * FROM edges WHERE case_id=? AND src=? ORDER BY edge_id", (case_id, f"fact:{key}"))
        for e in rows:
            d = decs.get(e["dst"])
            if not d:
                continue
            out.append({"decision_id": d["decision_id"], "seq": d["seq"], "role": d["role"], "verb": d["verb"],
                        "run_id": d["run_id"], "version": e["src_revision"], "field": e["field_path"],
                        "confidence": _confidence(e["kind"]), "status": d["status"], "at": d["created_at"]})
    return out


def _confidence(kind: str) -> str:
    return {"hard": "VERIFIED_DEPENDENCY", "possible": "POSSIBLE_INFLUENCE"}.get(kind, "UNKNOWN_DEPENDENCY")


def evidence_list(relay: Relay, case_id: str, q: str = "") -> list[dict[str, Any]]:
    j = relay.journal
    j.case(case_id)
    out = []
    for key, rev in sorted(j.heads(case_id).items()):
        vs = versions(relay, case_id, key)
        head = next(v for v in vs if v["version"] == rev)
        cons = _consumers(relay, case_id, key)
        row = {"id": key, "name": _evidence_name(key), "fact_type": head["fact_type"], "entity_id": head["entity_id"],
               "current_value": head["value"], "source": head["source_reference"], "version": rev,
               "versions": len(vs), "last_updated": head["recorded_at"], "dependent_decisions": len({c["decision_id"] for c in cons}),
               "consuming_agents": sorted({c["role"] for c in cons}), "verification_status": head["verification_status"],
               "simulatable": True}
        if q and q.lower() not in canonical(row).lower():
            continue
        out.append(row)
    # The approved register is evidence too, but read-only: Relay never edits it.
    for r in register.requests(j, case_id):
        row = {"id": f"register:{r['request_id']}", "name": f"Approved identity {r['request_id']} ({r['alias']})",
               "fact_type": "SUPPLIER_IDENTITY", "entity_id": f"entity:{r['alias']}",
               "current_value": {"vendor_id": r["vendor_id"], "legal_name": r["legal_name"], "domain": r.get("domain"),
                                 "approval": r.get("approval")},
               "source": r["source_ref"], "version": r["register_revision"], "versions": 1, "last_updated": None,
               "dependent_decisions": 0, "consuming_agents": ["independent verifier"],
               "verification_status": "VERIFIED", "simulatable": False}
        if q and q.lower() not in canonical(row).lower():
            continue
        out.append(row)
    return out


def _evidence_name(key: str) -> str:
    ns, _, name = key.partition(":")
    return {"alias": f"Vendor mapping: {name}", "policy": f"Purchase policy {name}"}.get(ns, key)


def evidence_detail(relay: Relay, case_id: str, key: str) -> dict[str, Any]:
    j = relay.journal
    j.case(case_id)
    if key.startswith("register:"):
        rid = key.split(":", 1)[1]
        r = next((x for x in register.requests(j, case_id) if x["request_id"] == rid), None)
        if not r:
            raise NotFound(f"unknown evidence {key}")
        return {"id": key, "name": _evidence_name(key), "read_only": True, "register_row": r, "versions": [],
                "dependencies": [], "consuming_agents": [], "external": _external(relay, case_id, key)}
    vs = versions(relay, case_id, key)
    cons = _consumers(relay, case_id, key)
    alias = key.split(":", 1)[1] if key.startswith("alias:") else None
    reg = next((r for r in register.requests(j, case_id) if r["alias"] == alias), None) if alias else None
    return {"id": key, "name": _evidence_name(key), "read_only": False, "versions": vs,
            "current": next(v for v in vs if v["is_head"]), "dependencies": cons,
            "consuming_agents": sorted({c["role"] for c in cons}), "register_row": reg,
            "external": _external(relay, case_id, key)}


def _external(relay: Relay, case_id: str, key: str) -> list[dict[str, Any]]:
    ensure_schema(relay)
    with relay.journal.connect() as c:
        rows = c.execute("SELECT * FROM external_evidence WHERE case_id=? AND fact_key=? ORDER BY retrieved_at DESC",
                         (case_id, key)).fetchall()
    return [dict(r) | {"query": loads(r["query"]), "candidates": loads(r["candidates"]),
                       "comparison": loads(r["comparison"])} for r in rows]


def record_meta(c, case_id: str, key: str, rev: int, change_type: str, effective_from: Optional[float],
                verification: str, supersedes: Optional[int]) -> None:
    ftype, entity, _ = _type_of(key)
    c.execute("INSERT OR REPLACE INTO evidence_meta VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
              (case_id, key, rev, WORKSPACE, entity, ftype, effective_from, None, change_type, verification,
               supersedes, time.time()))


# ====================================================================== traversal + applicability
def _reach(relay: Relay, case_id: str, key: str, new_value: dict[str, Any]) -> dict[str, Any]:
    """Union of downstream traversals from every recorded version whose value differs from the proposal.
    Each traversal is the existing O(V+E) BFS with a visited set, cycle detection and witness paths."""
    nodes: dict[str, dict[str, Any]] = {}
    issues: list[dict] = []
    edges_seen = 0
    for v in versions(relay, case_id, key):
        changed = {k for k in set(v["value"]) | set(new_value) if v["value"].get(k) != new_value.get(k)}
        if not changed:
            continue
        aff = repair.affected(relay, case_id, f"fact:{key}", v["version"], changed)
        issues += aff["issues"]
        for did in aff["nodes"]:
            w = aff["witness"][did]
            edges_seen += len(w)
            prev = nodes.get(did)
            kind = aff["kind"][did]
            if prev is None or (prev["kind"] == "possible" and kind == "hard"):
                nodes[did] = {"witness": w, "kind": kind, "from_version": v["version"], "changed": sorted(changed)}
    return {"nodes": nodes, "issues": issues}


def _topo(relay: Relay, case_id: str, ids: set[str]) -> tuple[list[str], list[str]]:
    """Kahn's algorithm over the reachable subgraph (recorded seq breaks ties). Leftovers are cycles."""
    decs = {d["decision_id"]: d for d in relay.journal.decisions(case_id)}
    indeg = {i: 0 for i in ids}
    out: dict[str, list[str]] = defaultdict(list)
    for e in relay.journal.edges(case_id):
        s, t = e["src"][4:] if e["src"].startswith("dec:") else None, e["dst"][4:]
        if s in ids and t in ids and t not in out[s]:
            out[s].append(t)
            indeg[t] += 1
    ready = sorted([i for i, n in indeg.items() if n == 0], key=lambda i: decs[i]["seq"])
    order = []
    while ready:
        n = ready.pop(0)
        order.append(n)
        for m in out[n]:
            indeg[m] -= 1
            if indeg[m] == 0:
                ready.append(m)
                ready.sort(key=lambda i: decs[i]["seq"])
    return order, [i for i in ids if i not in order]


def coverage(d: dict[str, Any]) -> str:
    """How much of a decision's input evidence was captured as (node, version) at record time."""
    rec = d.get("inputs") or {}
    values, sources = rec.get("values") or {}, rec.get("sources") or {}
    if not sources:
        return "UNKNOWN"
    tracked = {k for k in values if k in sources or k in ("terms", "po_id", "amount_paise", "request_id",
                                                           "hold_id", "notice_id", "policy_version")}
    return "FULL" if tracked >= set(values) else "PARTIAL"


# ====================================================================== counterfactual replay
REVERSIBLE = {"create_order": ("PAUSE", "draft can be paused"), "create_hold": ("RELEASE", "untouched hold can be released"),
              "create_supplier": ("NONE", "supplier records are kept"),
              "send_notice": ("IRREVERSIBLE", "a sent notice cannot be unsent")}


def _effect_summary(relay: Relay, case_id: str, d: dict[str, Any]) -> Optional[dict[str, Any]]:
    eff = relay.journal.effect(d["effect_id"]) if d.get("effect_id") else None
    if not eff:
        return None
    cur = relay.sandbox.read(case_id, eff["external_ref"]) if eff.get("external_ref") else None
    own = eff["decision_id"] == d["decision_id"]
    return {"op": eff["op"], "key": eff["operation_key"], "state": eff["claim_state"], "resource": eff["external_ref"],
            "payload": eff["payload"], "current": cur, "own": own,
            "reused_from": None if own else eff["decision_id"]}


def replay(relay: Relay, case_id: str, key: str, new_value: dict[str, Any], reach: dict[str, Any],
           applicable: set[str], change_type: str) -> dict[str, Any]:
    """Re-run the recorded rule version for every applicable decision, in topological order, over an
    isolated overlay. Only the corrected evidence and recomputed parents differ. No writes anywhere."""
    j = relay.journal
    fact_node = f"fact:{key}"
    order, cyclic = _topo(relay, case_id, applicable)
    recomputed: dict[str, dict[str, Any]] = {}
    klass: dict[str, str] = {}
    rows: dict[str, dict[str, Any]] = {}
    children: dict[str, list[str]] = defaultdict(list)
    for e in j.edges(case_id):
        if e["src"].startswith("dec:") and e["dst"][4:] in reach["nodes"]:
            children[e["src"][4:]].append(e["dst"][4:])
    for did in order + cyclic:
        d = j.decision(did)
        rule = RULES.get(d["rule_version"])
        rec = d["inputs"] or {}
        values = dict(rec.get("values") or {})
        sources = rec.get("sources") or {}
        problems, estimate = [], False
        if did in cyclic:
            problems.append("CYCLE")
        if rule is None:
            problems.append("RULE_VERSION_MISSING")
        if coverage(d) == "UNKNOWN":
            problems.append("UNTRACKED_INPUTS")
        if d["mode"] == "model":
            estimate = True       # the model chose what to propose; we cannot know what it would have chosen
        if reach["nodes"][did]["kind"] == "possible":
            estimate = True       # visible to the worker, not consumed by a rule
        original_ev, corrected_ev = [], []
        for name, src in sources.items():
            if src["node"] == fact_node:
                original_ev.append({"input": name, "evidence": key, "version": src["revision"], "field": src["field"],
                                    "value": values.get(name)})
                values[name] = new_value.get(src["field"])
                corrected_ev.append({"input": name, "evidence": key, "version": "proposed", "field": src["field"],
                                     "value": values[name]})
            elif src["node"].startswith("dec:") and src["node"][4:] in recomputed:
                pid = src["node"][4:]
                if klass.get(pid) == "UNRESOLVED":
                    problems.append("PARENT_UNRESOLVED")
                if klass.get(pid) == "MODEL_ESTIMATE":
                    estimate = True
                if name == "existing":
                    continue
                values[name] = repair._derive(recomputed[pid]["verb"], recomputed[pid]["result"])
            else:
                original_ev.append({"input": name, "evidence": src["node"].split(":", 1)[-1], "version": src["revision"],
                                    "field": src["field"], "value": values.get(name)})
        if d["verb"] == "ensure_supplier" and "vendor_id" in values and not problems:
            values["existing"] = repair._existing_as_of(relay, case_id, values["vendor_id"], d["seq"])
        old = normalized({"disposition": d["disposition"], "reason": d["reason"], "outcome": d["outcome"]})
        if problems:
            klass[did] = "UNRESOLVED"
            result = {"disposition": "REVIEW", "reason": problems[0], "outcome": {}, "op": None}
            new, changed = None, []
        else:
            result = rule(values)
            new = normalized(result)
            changed = [k for k in COMPARED if old.get(k) != new.get(k)]
            uses_policy = any(s["node"].startswith("fact:policy:") for s in sources.values())
            klass[did] = "MODEL_ESTIMATE" if estimate else ("POLICY_DERIVED" if changed and uses_policy else "DETERMINISTIC")
        recomputed[did] = {"verb": d["verb"], "result": result}
        orig_eff = _effect_summary(relay, case_id, d)
        alt_op = result.get("op")
        applied = bool(orig_eff and orig_eff["own"] and orig_eff["state"] == EffectState.APPLIED.value)
        if klass[did] == "UNRESOLVED":
            kind = "UNCERTAIN"
        elif not changed:
            kind = "UNCHANGED"
        elif alt_op and (not applied or orig_eff["key"] != alt_op["key"]):
            kind = "ADDED"         # an operation that should exist under corrected evidence
        elif applied and not alt_op:
            kind = "REMOVED"       # an operation that should never have occurred
        else:
            kind = "MODIFIED"
        if klass[did] in ("UNRESOLVED",):
            state = "INSUFFICIENT_EVIDENCE"
        elif klass[did] == "MODEL_ESTIMATE" or change_type == "DISPUTED_EVIDENCE":
            state = "REQUIRES_REVIEW"
        elif changed:
            state = "INVALIDATED"
        else:
            state = "UNCHANGED_AFTER_REPLAY"
        rev = REVERSIBLE.get((orig_eff or {}).get("op") or "", None) if kind == "REMOVED" else None
        if klass[did] in ("MODEL_ESTIMATE", "UNRESOLVED") or change_type == "DISPUTED_EVIDENCE":
            eligible = "NOT_ELIGIBLE"
        elif kind == "UNCHANGED":
            eligible = "NO_ACTION"
        elif rev and rev[0] == "IRREVERSIBLE":
            eligible = "MANUAL_REVIEW"
        else:
            eligible = "ELIGIBLE"
        money = None
        if applied and orig_eff["op"] in ("create_order", "create_hold"):  # only effects this decision produced
            cur = orig_eff["current"] or {}
            money = {"amount_paise": orig_eff["payload"].get("amount_paise"),
                     "kind": "reserved" if orig_eff["op"] == "create_hold" else "draft order",
                     "status_now": cur.get("status"), "po_id": orig_eff["payload"].get("po_id")}
        goal = next((g for g in j.goals(case_id) if g["goal_id"] == d["goal_id"]), {})
        rows[did] = {
            "decision_id": did, "seq": d["seq"], "request_id": goal.get("request_id"),
            "agent": {"role": d["role"], "run_id": d["run_id"], "mode": d["mode"]}, "operation": d["verb"],
            "rule_version": d["rule_version"], "original": {"outcome": old, "effect": orig_eff},
            "alternative": {"outcome": new, "effect": ({"op": alt_op["op"], "key": alt_op["key"], "payload": alt_op["payload"]}
                                                       if alt_op else None)},
            "original_evidence": original_ev, "corrected_evidence": corrected_ev, "changed_fields": changed,
            "recorded_reason": d["reason"], "recomputed_reason": result.get("reason"),
            "downstream": sorted(set(children.get(did, [])) & set(reach["nodes"])), "replay_confidence": klass[did],
            "assessment": state, "recovery_eligibility": eligible, "change_kind": kind, "problems": problems,
            "financial": money, "reversibility": rev[0] if rev else None, "reversibility_note": rev[1] if rev else None,
            "witness": reach["nodes"][did]["witness"], "dependency": _confidence(reach["nodes"][did]["kind"]),
            "coverage": coverage(d), "applicable": True, "at": d["created_at"]}
    return {"rows": [rows[i] for i in order + cyclic], "cycles": cyclic}


# ====================================================================== simulate / confirm / cancel
def simulate(relay: Relay, case_id: str, fact_key: str, proposed: dict[str, Any], change_type: str,
             reason: str, source_ref: str, effective_from: Any = None,
             expected_revision: Optional[int] = None) -> dict[str, Any]:
    """Stage A. Read-only: nothing is committed to the registry and the destination sees zero writes."""
    ensure_schema(relay)
    j = relay.journal
    j.case(case_id)
    if change_type not in CHANGE_TYPES:
        raise Invalid(f"change_type must be one of {', '.join(CHANGE_TYPES)}", code="INVALID_CHANGE_TYPE")
    if fact_key.startswith("register:"):
        raise Invalid("the approved register is read-only evidence; Relay never edits it", code="READ_ONLY_EVIDENCE")
    head = j.fact(case_id, fact_key)
    if head is None:
        raise NotFound(f"unknown evidence {fact_key}")
    if expected_revision is not None and expected_revision != head["revision"]:
        raise Conflict("evidence changed since you opened it; reload", code="STALE_REVISION",
                       current_revision=head["revision"])
    clean = {k: v for k, v in (proposed or {}).items() if v not in (None, "")}
    unknown = set(clean) - set(head["value"])
    if unknown:
        raise Invalid(f"unknown field(s) for this evidence: {', '.join(sorted(unknown))}", code="INVALID_EVIDENCE")
    new_value = dict(head["value"]) | clean
    changed = sorted(k for k in new_value if head["value"].get(k) != new_value.get(k))
    if not changed:
        raise Invalid("the proposal changes nothing", code="NO_OP")
    eff_from = _parse_time(effective_from)
    if change_type in RETROACTIVE:
        eff_from = None
    elif eff_from is None:
        eff_from = time.time()      # new information / policy change: effective from now unless dated
    t0 = time.time()
    with j.tx() as c:
        j.event(c, case_id, "IMPACT_ANALYSIS_STARTED", {"fact": fact_key, "change_type": change_type,
                                                        "from": {k: head["value"].get(k) for k in changed},
                                                        "to": {k: new_value.get(k) for k in changed}})
    snap0 = relay.sandbox.snapshot(case_id)
    keys0 = relay.sandbox.key_count(case_id)
    with case_lock(case_id):
        reach = _reach(relay, case_id, fact_key, new_value)
        decs = {d["decision_id"]: d for d in j.decisions(case_id)}
        applicable, not_applicable, superseded = set(), [], []
        for did, n in reach["nodes"].items():
            root = n["witness"][0]["to"][4:]
            d = decs[did]
            if d["status"] in (DecisionStatus.SUPERSEDED.value, DecisionStatus.REMEDIATED.value) or d["mode"] == "repair":
                superseded.append(did)
            elif eff_from is not None and decs[root]["created_at"] < eff_from:
                not_applicable.append(did)
            else:
                applicable.add(did)
        rp = replay(relay, case_id, fact_key, new_value, reach, applicable, change_type)
    snap1 = relay.sandbox.snapshot(case_id)
    if snap1["writes"] != snap0["writes"] or relay.sandbox.key_count(case_id) != keys0:
        raise RuntimeError("simulation must make zero destination writes")      # invariant, never expected
    sid = new_id("sim")
    result = {"rows": rp["rows"], "cycles": rp["cycles"], "issues": reach["issues"],
              "not_applicable": sorted(not_applicable, key=lambda i: decs[i]["seq"]),
              "superseded": sorted(superseded, key=lambda i: decs[i]["seq"]),
              "reached": len(reach["nodes"]), "traversed_edges": sum(len(n["witness"]) for n in reach["nodes"].values()),
              "examined": [d["decision_id"] for d in decs.values() if d["mode"] != "repair"],
              "previous": head["value"], "proposed": new_value, "changed_fields": changed,
              "base_revision": head["revision"], "destination_writes": 0, "available_paise": snap0["available_paise"],
              "opening_paise": snap0["opening_paise"], "compute_ms": round((time.time() - t0) * 1000, 1),
              "effective_from": eff_from}
    with j.tx() as c:
        c.execute("INSERT INTO simulations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (sid, case_id, WORKSPACE, fact_key, head["revision"], canonical(new_value), change_type, eff_from,
                   reason, source_ref, "SIMULATED", canonical(result), time.time(), None, None, None))
        for r in rp["rows"]:
            c.execute("INSERT INTO assessments VALUES (?,?,?,?,?)",
                      (sid, r["decision_id"], r["assessment"], r["replay_confidence"],
                       canonical({"change_kind": r["change_kind"], "eligibility": r["recovery_eligibility"]})))
        for did in not_applicable:
            c.execute("INSERT INTO assessments VALUES (?,?,?,?,?)",
                      (sid, did, "VALID", None, canonical({"why": "evidence version not in effect when this decision ran"})))
        for did in superseded:
            c.execute("INSERT INTO assessments VALUES (?,?,?,?,?)", (sid, did, "SUPERSEDED", None, canonical({})))
        j.event(c, case_id, "simulation", {"simulation_id": sid, "fact": fact_key, "change_type": change_type,
                                           "reached": len(reach["nodes"])})
        j.event(c, case_id, "REPLAY_COMPLETED", {"simulation_id": sid, "read_only": True, "destination_writes": 0,
                                                 "replayed": len(rp["rows"]),
                                                 "changed": sum(1 for r in rp["rows"] if r["assessment"] == "INVALIDATED"),
                                                 "compute_ms": result["compute_ms"]})
    return simulation(relay, case_id, sid)


def _sim_row(relay: Relay, case_id: str, sid: str) -> dict[str, Any]:
    ensure_schema(relay)
    with relay.journal.connect() as c:
        r = c.execute("SELECT * FROM simulations WHERE simulation_id=?", (sid,)).fetchone()
    if not r or r["case_id"] != case_id or r["workspace_id"] != WORKSPACE:
        raise NotFound("unknown simulation in this case")
    return dict(r) | {"proposed": loads(r["proposed"]), "result": loads(r["result"])}


def simulation(relay: Relay, case_id: str, sid: str) -> dict[str, Any]:
    s = _sim_row(relay, case_id, sid)
    return {"simulation_id": sid, "case_id": case_id, "fact_key": s["fact_key"], "base_revision": s["base_revision"],
            "change_type": s["change_type"], "effective_from": s["effective_from"], "reason": s["reason"],
            "source_ref": s["source_ref"], "status": s["status"], "created_at": s["created_at"],
            "decided_at": s["decided_at"], "correction_id": s["correction_id"], "plan_id": s["plan_id"],
            "read_only": s["status"] == "SIMULATED", "impact": impact(relay, case_id, sid),
            "assessments": assessments(relay, case_id, sid)}


def simulations(relay: Relay, case_id: str) -> list[dict[str, Any]]:
    ensure_schema(relay)
    with relay.journal.connect() as c:
        rows = c.execute("SELECT simulation_id, fact_key, change_type, status, created_at, plan_id FROM simulations "
                         "WHERE case_id=? ORDER BY created_at", (case_id,)).fetchall()
    return [dict(r) for r in rows]


def assessments(relay: Relay, case_id: str, sid: str) -> list[dict[str, Any]]:
    """Per-decision assessment for this simulation, overlaid with what recovery has since done.
    Stored assessments are never rewritten; RECOVERED is computed from current decision status."""
    _sim_row(relay, case_id, sid)
    decs = {d["decision_id"]: d for d in relay.journal.decisions(case_id)}
    with relay.journal.connect() as c:
        stored = {r["decision_id"]: dict(r) for r in c.execute("SELECT * FROM assessments WHERE simulation_id=?", (sid,))}
    out = []
    for d in sorted(decs.values(), key=lambda x: x["seq"]):
        if d["mode"] == "repair":
            continue
        a = stored.get(d["decision_id"])
        state = a["state"] if a else "VALID"
        now = state
        if state == "INVALIDATED" and d["status"] in (DecisionStatus.REMEDIATED.value, DecisionStatus.SUPERSEDED.value):
            now = "RECOVERED"
        elif state == "INVALIDATED" and d["status"] == DecisionStatus.ESCALATED.value:
            now = "REQUIRES_REVIEW"
        out.append({"decision_id": d["decision_id"], "seq": d["seq"], "role": d["role"], "verb": d["verb"],
                    "assessment": state, "current": now, "replay_class": a["replay_class"] if a else None,
                    "decision_status": d["status"]})
    return out


def cancel(relay: Relay, case_id: str, sid: str) -> dict[str, Any]:
    s = _sim_row(relay, case_id, sid)
    if s["status"] != "SIMULATED":
        raise Conflict(f"simulation is {s['status']}", code="SIMULATION_STATE")
    with relay.journal.tx() as c:
        c.execute("UPDATE simulations SET status='CANCELLED', decided_at=? WHERE simulation_id=?", (time.time(), sid))
        relay.journal.event(c, case_id, "simulation_cancelled", {"simulation_id": sid})
    return simulation(relay, case_id, sid)


def confirm(relay: Relay, case_id: str, sid: str, reviewer: str = "operator") -> dict[str, Any]:
    """Stage B. Persist the new evidence version (original preserved), mark only applicable decisions
    stale, and derive a recovery plan from current state. Requires explicit reviewer action."""
    j = relay.journal
    s = _sim_row(relay, case_id, sid)
    if s["status"] != "SIMULATED":
        raise Conflict(f"simulation is {s['status']}", code="SIMULATION_STATE")
    if s["change_type"] == "DISPUTED_EVIDENCE":
        raise Invalid("disputed evidence cannot be confirmed; resolve the dispute and simulate again",
                      code="DISPUTED_EVIDENCE")
    res = s["result"]
    rows = res["rows"]
    stale_ids = [r["decision_id"] for r in rows if r["assessment"] in ("INVALIDATED", "REQUIRES_REVIEW",
                                                                        "INSUFFICIENT_EVIDENCE")]
    repairable = [r for r in rows if r["assessment"] == "INVALIDATED"
                  and r["replay_confidence"] in ("DETERMINISTIC", "POLICY_DERIVED")]
    with case_lock(case_id):
        head = j.fact(case_id, s["fact_key"])
        if head["revision"] != s["base_revision"]:
            raise Conflict("evidence changed after this simulation; simulate again", code="STALE_SIMULATION",
                           current_revision=head["revision"])
        with j.tx() as c:
            rev = j.append_fact(c, case_id, s["fact_key"], s["proposed"], s["source_ref"], reviewer, s["reason"],
                                expected_revision=s["base_revision"])
            record_meta(c, case_id, s["fact_key"], rev, s["change_type"], s["effective_from"], "CONFIRMED",
                        s["base_revision"])
            c.execute("UPDATE cases SET revision=revision+1 WHERE case_id=?", (case_id,))
            for did in stale_ids:
                c.execute("UPDATE decisions SET status=? WHERE decision_id=? AND status=?",
                          (DecisionStatus.STALE.value, did, DecisionStatus.CURRENT.value))
            aff = {"nodes": [r["decision_id"] for r in repairable],
                   "witness": {r["decision_id"]: r["witness"] for r in repairable},
                   "kind": {r["decision_id"]: ("hard" if r["dependency"] == "VERIFIED_DEPENDENCY" else "possible")
                            for r in repairable}, "issues": res.get("issues", [])}
            cid = new_id("cor")
            latest = scanner.latest_scan(j, case_id)
            c.execute("INSERT INTO corrections VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (cid, case_id, s["fact_key"], s["base_revision"], rev, reviewer, s["reason"], s["source_ref"],
                       time.time(), canonical(res["changed_fields"]), canonical(aff), None,
                       latest["scan_id"] if latest else None))
            if aff["nodes"] or stale_ids:
                c.execute("INSERT INTO incidents VALUES (?,?,?,?,?)", (new_id("inc"), case_id, cid, "OPEN", time.time()))
            c.execute("UPDATE simulations SET status='CONFIRMED', decided_at=?, correction_id=? WHERE simulation_id=?",
                      (time.time(), cid, sid))
            j.event(c, case_id, "correction", {"correction_id": cid, "fact": s["fact_key"], "from": s["base_revision"],
                                               "to": rev, "affected": len(stale_ids), "simulation_id": sid})
    plan, blocker = None, None
    if aff["nodes"]:
        try:
            plan = repair.preview(relay, case_id, cid)
        except Conflict as e:
            blocker = {"code": e.code, "message": str(e)}
        if plan:
            with j.tx() as c:
                c.execute("UPDATE simulations SET plan_id=? WHERE simulation_id=?", (plan["plan_id"], sid))
    return {"simulation": simulation(relay, case_id, sid), "correction_id": cid, "new_version": rev,
            "preserved_version": s["base_revision"], "stale_decisions": stale_ids,
            "recovery": recovery_view(relay, case_id, plan["plan_id"]) if plan else None, "blocker": blocker}


# ====================================================================== impact report
def impact(relay: Relay, case_id: str, sid: str) -> dict[str, Any]:
    s = _sim_row(relay, case_id, sid)
    res = s["result"]
    rows = res["rows"]
    examined = len(res["examined"])
    changed = [r for r in rows if r["change_kind"] != "UNCHANGED" and r["assessment"] == "INVALIDATED"]
    uncertain = [r for r in rows if r["assessment"] in ("REQUIRES_REVIEW", "INSUFFICIENT_EVIDENCE")]
    direct = [r for r in rows if len(r["witness"]) == 1]
    indirect = [r for r in rows if len(r["witness"]) > 1]
    disc = discover(relay, case_id, sid)
    fin = exposure(relay, case_id, rows)
    removed = [r for r in changed if r["change_kind"] == "REMOVED"]
    return {"simulation_id": sid, "correction_id": s["correction_id"], "fact": s["fact_key"],
            "fact_type": _type_of(s["fact_key"])[0], "change_type": s["change_type"],
            "previous_value": {k: res["previous"].get(k) for k in res["changed_fields"]},
            "proposed_value": {k: res["proposed"].get(k) for k in res["changed_fields"]},
            "source": s["source_ref"], "decisions_examined": examined, "reachable": res["reached"],
            "traversed_edges": res["traversed_edges"], "direct": len(direct), "indirect": len(indirect),
            "affected_decisions": len(changed), "unchanged_decisions": examined - len(changed) - len(uncertain),
            "not_applicable": len(res["not_applicable"]), "uncertain": len(uncertain),
            "agents_affected": sorted({r["agent"]["role"] for r in changed}),
            "missing_actions": sum(1 for f in disc["findings"] if f["kind"] == "MISSING_ACTION"),
            "incorrect_effects": sum(1 for f in disc["findings"] if f["kind"] == "INCORRECT_ACTION"),
            "reversible_operations": sum(1 for r in removed if r["reversibility"] in ("PAUSE", "RELEASE")),
            "irreversible_effects": sum(1 for r in removed if r["reversibility"] == "IRREVERSIBLE"),
            "currency": "INR", **fin, "destination_writes": res["destination_writes"],
            "compute_ms": res["compute_ms"], "cycles": len(res["cycles"]), "read_only": s["status"] == "SIMULATED"}


def exposure(relay: Relay, case_id: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Money tied to effects that should not exist, from current destination reads. A draft order and the
    hold reserved against it are one exposure (grouped by order), never added together."""
    by_po: dict[str, dict[str, int]] = defaultdict(dict)
    reserved = committed = 0
    for r in rows:
        if r["change_kind"] != "REMOVED" or not r["financial"]:
            continue
        eff = r["original"]["effect"] or {}
        cur = eff.get("current") or {}
        po = r["financial"]["po_id"]
        amount = cur.get("amount_paise", r["financial"]["amount_paise"]) or 0
        if eff.get("op") == "create_hold" and cur.get("status") == "ACTIVE":
            reserved += amount
            by_po[po]["hold"] = amount
        if eff.get("op") == "create_order" and cur.get("status") in ("DRAFT", "ISSUED", "APPROVED"):
            by_po[po]["order"] = amount
            if cur.get("status") in ("ISSUED", "APPROVED"):
                committed += amount
    potential = sum(max(v.values()) for v in by_po.values() if v)
    return {"reserved_paise": reserved, "committed_paise": committed, "transferred_paise": 0,
            "potential_exposure_paise": potential, "reserved": rupees(reserved), "committed": rupees(committed),
            "transferred": rupees(0), "potential_exposure": rupees(potential),
            "exposure_note": "No payment operation exists in this system, so nothing was transferred. "
                             "Linked order and hold amounts are counted once."}


# ====================================================================== execution diff
def diff(relay: Relay, case_id: str, sid: str) -> dict[str, Any]:
    s = _sim_row(relay, case_id, sid)
    res = s["result"]
    rows = {r["decision_id"]: r for r in res["rows"]}
    na = set(res["not_applicable"])
    out = []
    for d in relay.journal.decisions(case_id):
        if d["mode"] == "repair":
            continue
        r = rows.get(d["decision_id"])
        goal = next((g for g in relay.journal.goals(case_id) if g["goal_id"] == d["goal_id"]), {})
        if r is None:
            eff = _effect_summary(relay, case_id, d)
            o = normalized({"disposition": d["disposition"], "reason": d["reason"], "outcome": d["outcome"]})
            out.append({"decision_id": d["decision_id"], "seq": d["seq"], "request_id": goal.get("request_id"),
                        "agent": d["role"], "operation": d["verb"], "change": "UNCHANGED",
                        "why": "evidence version not in effect when this ran" if d["decision_id"] in na
                        else "no dependency path from the corrected evidence",
                        "original": {"outcome": o, "effect": eff}, "alternative": {"outcome": o, "effect": eff and {
                            "op": eff["op"], "key": eff["key"], "payload": eff["payload"]}},
                        "input_evidence": [], "changed_fields": [], "financial": None, "confidence": "DETERMINISTIC",
                        "tags": []})
            continue
        tags = []
        if r["change_kind"] == "ADDED":
            tags.append("missing")
        if r["change_kind"] in ("REMOVED", "MODIFIED"):
            tags.append("incorrect")
        if r["financial"]:
            tags.append("financial")
        if r["reversibility"] == "IRREVERSIBLE":
            tags.append("irreversible")
        if r["assessment"] in ("REQUIRES_REVIEW", "INSUFFICIENT_EVIDENCE"):
            tags.append("uncertain")
        out.append({"decision_id": r["decision_id"], "seq": r["seq"], "request_id": r["request_id"],
                    "agent": r["agent"]["role"], "operation": r["operation"], "change": r["change_kind"],
                    "why": f"{r['recorded_reason']} -> {r['recomputed_reason']}",
                    "original": r["original"], "alternative": r["alternative"],
                    "input_evidence": r["original_evidence"] + r["corrected_evidence"],
                    "changed_fields": r["changed_fields"], "financial": r["financial"],
                    "confidence": r["replay_confidence"], "assessment": r["assessment"],
                    "eligibility": r["recovery_eligibility"], "reversibility": r["reversibility"], "tags": tags})
    imp = impact(relay, case_id, sid)
    summary = [f"{imp['affected_decisions']} decisions affected"]
    added = [x for x in out if x["change"] == "ADDED"]
    for a in added:
        op = (a["alternative"]["effect"] or {})
        if op.get("op") == "create_supplier":
            summary.append(f"1 missing supplier ({op['payload']['vendor_id']})")
        elif op:
            summary.append(f"1 missing {op.get('op')}")
    if imp["reserved_paise"]:
        summary.append(f"{imp['reserved']} reserved against an incorrect draft")
    if imp["irreversible_effects"]:
        summary.append(f"{imp['irreversible_effects']} irreversible notification")
    summary.append(f"{imp['unchanged_decisions']} unaffected decisions")
    if imp["uncertain"]:
        summary.append(f"{imp['uncertain']} uncertain")
    return {"simulation_id": sid, "summary": summary, "rows": sorted(out, key=lambda x: x["seq"]), "impact": imp}


# ====================================================================== dependency graph
def graph(relay: Relay, case_id: str, sid: Optional[str] = None) -> dict[str, Any]:
    """The recorded dependency graph, typed. Every edge comes from a stored table (edges, decisions,
    effects, steps, register); the simulation only colours nodes and adds proposed nodes, which are marked."""
    j = relay.journal
    s = _sim_row(relay, case_id, sid) if sid else None
    rows = {r["decision_id"]: r for r in (s["result"]["rows"] if s else [])}
    na = set(s["result"]["not_applicable"]) if s else set()
    nodes: dict[str, dict] = {}
    edges: list[dict] = []

    def node(nid, ntype, label, status="neutral", **kw):
        nodes.setdefault(nid, {"id": nid, "type": ntype, "label": label, "status": status, **kw})

    def edge(src, dst, rel, conf, prov, at=None, version=None, field=None, proposed=False):
        edges.append({"id": f"e{len(edges)}", "source": src, "target": dst, "relationship": rel, "confidence": conf,
                      "provenance": prov, "timestamp": at, "evidence_version": version, "field": field,
                      "proposed": proposed})

    decs = j.decisions(case_id)
    goals = {g["goal_id"]: g for g in j.goals(case_id)}
    runs = {r["run_id"]: r for r in j.runs(case_id)}
    reg = {r["request_id"]: r for r in register.requests(j, case_id)}
    for rid, r in reg.items():
        node(f"obl:{rid}", "BUSINESS_OBLIGATION", f"{rid} · {r['alias']} → {r['vendor_id']}", "verified",
             detail={"source": r["source_ref"], "vendor_id": r["vendor_id"], "approval": r.get("approval")})
    for d in decs:
        did = d["decision_id"]
        g = goals.get(d["goal_id"], {})
        r = rows.get(did)
        if d["mode"] == "repair":
            status = "proposed"
        elif r:
            status = {"INVALIDATED": "invalid", "REQUIRES_REVIEW": "review", "INSUFFICIENT_EVIDENCE": "review",
                      "UNCHANGED_AFTER_REPLAY": "ok"}.get(r["assessment"], "ok")
        else:
            status = "ok"
        node(f"dec:{did}", "DECISION", f"{g.get('request_id', '?')} {d['verb']} · {d['disposition']}", status,
             seq=d["seq"], role=d["role"], request_id=g.get("request_id"), decision_status=d["status"],
             replay=r, not_applicable=did in na)
        if d["run_id"] in runs and d["mode"] != "repair":
            run = runs[d["run_id"]]
            node(f"run:{run['run_id']}", "AGENT_RUN", f"{run['role']} agent", "ok", role=run["role"], mode=run["mode"])
            edge(f"run:{run['run_id']}", f"dec:{did}", "TRIGGERED", "VERIFIED_DEPENDENCY",
                 f"run {run['run_id']} recorded tool call {d['tool_call_id']}", d["created_at"])
        if g.get("request_id"):
            node(f"intent:{g['goal_id']}", "INTENT", f"intent {g['request_id']} · {g['task']}", "ok")
            edge(f"intent:{g['goal_id']}", f"dec:{did}", "DERIVED_FROM", "VERIFIED_DEPENDENCY",
                 "goal assigned before the run", d["created_at"])
            if g["request_id"] in reg and d["verb"] == "ensure_supplier" and d["disposition"] in ("EXECUTE", "REUSE"):
                edge(f"dec:{did}", f"obl:{g['request_id']}", "FULFILLS", "VERIFIED_DEPENDENCY",
                     "goal request ID matches the approved register row", d["created_at"])
        eff = j.effect(d["effect_id"]) if d["effect_id"] else None
        if eff and eff["external_ref"]:
            cur = relay.sandbox.read(case_id, eff["external_ref"])
            est = "invalid" if r and r["change_kind"] == "REMOVED" else "ok"
            node(f"res:{eff['external_ref']}", "EXTERNAL_EFFECT", f"{eff['external_ref']} · {(cur or {}).get('status', 'present')}",
                 est, op=eff["op"], current=cur)
            edge(f"dec:{did}", f"res:{eff['external_ref']}", "PRODUCED", "VERIFIED_DEPENDENCY",
                 f"effect {eff['effect_id']} read back as {eff['claim_state']}", d["created_at"])
        if d["disposition"] == "REUSE" and d["prior_effect_id"]:
            prior = j.effect(d["prior_effect_id"])
            if prior and prior["external_ref"]:
                edge(f"res:{prior['external_ref']}", f"dec:{did}", "REUSED", "VERIFIED_DEPENDENCY",
                     "dispatcher found an applied effect for the same business key", d["created_at"])
    for e in j.edges(case_id):
        dst = e["dst"]
        if dst not in nodes:
            continue
        src = e["src"]
        at = nodes[dst].get("seq") and next((d["created_at"] for d in decs if f"dec:{d['decision_id']}" == dst), None)
        if src.startswith("fact:"):
            key = src[5:]
            nid = f"ev:{key}@{e['src_revision']}"
            node(nid, "EVIDENCE", f"{_evidence_name(key)} v{e['src_revision']}",
                 "challenged" if s and key == s["fact_key"] else "ok", fact_key=key, version=e["src_revision"],
                 value=(j.fact(case_id, key, e["src_revision"]) or {}).get("value"))
            edge(nid, dst, "CONSUMED", _confidence(e["kind"]), "dispatcher handle bound to the run", at,
                 e["src_revision"], e["field_path"])
        elif src.startswith("obs:"):
            nid = f"ev:{src}@{e['src_revision']}"
            node(nid, "EVIDENCE", f"budget observation (dest rev {e['src_revision']})", "ok")
            edge(nid, dst, "CONSUMED", _confidence(e["kind"]), "destination read at decision time", at,
                 e["src_revision"], e["field_path"])
        elif src.startswith("dec:") and src in nodes:
            rel = "REUSED" if e["field_path"].startswith("effect") else "DEPENDS_ON"
            edge(src, dst, rel, _confidence(e["kind"]), "parent decision consumed through a handle", at, None,
                 e["field_path"])
        elif src.startswith("step:"):
            continue
        else:
            edge(src, dst, "DEPENDS_ON", "UNKNOWN_DEPENDENCY", "source node not in this graph", at)
    if s:
        key = s["fact_key"]
        pid = f"ev:{key}@proposed"
        node(pid, "EVIDENCE", f"{_evidence_name(key)} (proposed)", "corrected", fact_key=key, version="proposed",
             value=s["proposed"], change_type=s["change_type"])
        for n in list(nodes.values()):
            if n["type"] == "EVIDENCE" and n.get("fact_key") == key and n["id"] != pid:
                edge(pid, n["id"], "SUPERSEDES", "VERIFIED_DEPENDENCY", f"{s['change_type']} proposed by operator",
                     s["created_at"], n.get("version"), ",".join(s["result"]["changed_fields"]), proposed=True)
        for r in s["result"]["rows"]:
            if r["change_kind"] == "ADDED" and r["alternative"]["effect"]:
                op = r["alternative"]["effect"]
                mid = f"missing:{op['key']}"
                node(mid, "MISSING_ACTION", f"required: {op['op']} {op['payload'].get('vendor_id', '')}".strip(),
                     "proposed", operation=op, decision_id=r["decision_id"])
                edge(f"dec:{r['decision_id']}", mid, "SUPPRESSED", "VERIFIED_DEPENDENCY",
                     f"recorded {r['recorded_reason']}; replay under corrected evidence gives {r['recomputed_reason']}",
                     r["at"], proposed=True)
                if r["request_id"] in reg:
                    edge(mid, f"obl:{r['request_id']}", "FULFILLS", "VERIFIED_DEPENDENCY",
                         "would satisfy the approved register row", None, proposed=True)
        plan_id = s["plan_id"]
        if plan_id:
            for st in j.steps(plan_id):
                rid = f"rec:{st['step_id']}"
                node(rid, "RECOVERY_ACTION", f"{CLASSIFY[st['action']]} {st['resource']}",
                     "ok" if st["state"] in (StepState.VERIFIED.value,) else "review" if st["state"] == StepState.OPEN_REVIEW.value else "proposed",
                     state=st["state"])
                if st["action"] == StepAction.REGISTER_SUPPLIER.value:
                    tgt = next((n["id"] for n in nodes.values() if n["type"] == "MISSING_ACTION"), None)
                    if tgt:
                        edge(rid, tgt, "FULFILLS", "VERIFIED_DEPENDENCY", "recovery step from the approved plan", None)
                else:
                    tgt = f"res:{st['resource']}"
                    if tgt in nodes:
                        edge(rid, tgt, "COMPENSATES", "VERIFIED_DEPENDENCY", "recovery step from the approved plan", None)
    # impact depth from the proposed evidence, for propagation animation
    depth: dict[str, int] = {}
    if s:
        adj: dict[str, list[str]] = defaultdict(list)
        for e in edges:
            if e["relationship"] in ("CONSUMED", "DEPENDS_ON", "PRODUCED", "SUPPRESSED", "REUSED"):
                adj[e["source"]].append(e["target"])
        start = [n["id"] for n in nodes.values() if n["type"] == "EVIDENCE" and n.get("fact_key") == s["fact_key"]]
        q = deque((n, 0 if n.endswith("@proposed") else 1) for n in start)
        while q:
            n, k = q.popleft()
            if n in depth:
                continue
            depth[n] = k
            for m in adj[n]:
                if m not in depth and (not m.startswith("dec:") or m[4:] in rows):
                    q.append((m, k + 1))
    for n in nodes.values():
        n["impact_depth"] = depth.get(n["id"])
    return {"simulation_id": sid, "nodes": list(nodes.values()), "edges": edges,
            "legend": {"ok": "unaffected or verified", "review": "requires review or uncertain",
                       "invalid": "invalidated decision or incorrect effect", "proposed": "proposed alternative action",
                       "corrected": "corrected evidence", "challenged": "evidence version under challenge"}}


# ====================================================================== missing-action discovery
_MISSING_MSG = "Expected operation is missing. The execution cause is unknown."


def discover(relay: Relay, case_id: str, sid: Optional[str] = None) -> dict[str, Any]:
    """Compare three independent sources: business obligations, the destination, and receipts.
    With a simulation, also compare the counterfactual obligations with the destination."""
    j = relay.journal
    snap = relay.sandbox.read_snapshot(case_id)
    complete = bool(snap.get("complete"))
    findings: list[dict] = []
    seen: set[str] = set()

    def add(kind, status, message, sources, **kw):
        fid = digest({"k": kind, "r": kw.get("resource"), "q": kw.get("request_id"), "d": kw.get("decision_id")})[:12]
        if fid in seen:
            return
        seen.add(fid)
        findings.append({"finding_id": f"tt_{fid}", "kind": kind, "status": status, "message": message,
                         "sources": sources, **kw})

    decs = j.decisions(case_id)
    goals = {g["request_id"]: g for g in j.goals(case_id)}
    by_goal: dict[str, list] = defaultdict(list)
    for d in decs:
        by_goal[d["goal_id"]].append(d)
    sup_by_vendor = {s["vendor_id"]: s for s in snap.get("suppliers", [])}
    # 1. approved register obligations vs destination, explained by receipts
    for r in register.requests(j, case_id):
        if not complete:
            add("UNVERIFIED_OUTCOME", "UNKNOWN", f"Destination read incomplete ({snap.get('error')}): "
                f"{r['request_id']} is UNKNOWN, not missing.", ["obligation", "destination"], request_id=r["request_id"],
                resource=f"vendor:{r['vendor_id']}")
            continue
        if r["vendor_id"] in sup_by_vendor:
            continue
        g = goals.get(r["request_id"])
        ds = [d for d in by_goal.get(g["goal_id"], [])] if g else []
        orig = next((d for d in ds if d["mode"] != "repair"), None)
        if not orig:
            add("MISSING_ACTION", "MISSING", _MISSING_MSG, ["obligation", "destination"], request_id=r["request_id"],
                resource=f"vendor:{r['vendor_id']}", cause="UNKNOWN_CAUSE")
            continue
        out = orig.get("outcome") or {}
        if orig["disposition"] == "REUSE" and out.get("vendor_id") != r["vendor_id"]:
            add("MISSING_ACTION", "MISSING", f"No supplier exists for {r['vendor_id']}. The agent reused "
                f"{out.get('supplier_id')} ({out.get('vendor_id')}) instead of creating one.",
                ["obligation", "destination", "receipts"], request_id=r["request_id"],
                resource=f"vendor:{r['vendor_id']}", decision_id=orig["decision_id"], cause="INVALID_REUSE")
            add("INVALID_REUSE", "INCORRECT", f"{orig['reason']}: reused {out.get('vendor_id')} for a request the "
                f"register assigns to {r['vendor_id']}.", ["obligation", "receipts"], request_id=r["request_id"],
                decision_id=orig["decision_id"], resource=f"vendor:{r['vendor_id']}")
        elif orig["disposition"] == "NO_PROPOSAL":
            add("MISSING_ACTION", "MISSING", "The agent produced no tool call for this request.",
                ["obligation", "destination", "receipts"], request_id=r["request_id"],
                resource=f"vendor:{r['vendor_id']}", decision_id=orig["decision_id"], cause="NO_TOOL_CALL")
        else:
            add("MISSING_ACTION", "MISSING", f"No supplier exists for {r['vendor_id']}. Receipt: {orig['disposition']} "
                f"{orig['reason']}.", ["obligation", "destination", "receipts"], request_id=r["request_id"],
                resource=f"vendor:{r['vendor_id']}", decision_id=orig["decision_id"], cause="RECEIPT_DOES_NOT_EXPLAIN")
    # 2. task obligations with no execution at all
    tasks = relay.tasks(case_id)
    for t in tasks:
        g = goals.get(t.request_id)
        if g and by_goal.get(g["goal_id"]):
            continue
        res = {"ensure_supplier": None, "draft_po": f"order:{t.po_id}", "reserve": f"hold:{t.hold_id}",
               "notice": f"notice:{t.notice_id}"}.get(t.task)
        if res is None:
            continue    # supplier obligations are checked against the register above
        present = complete and relay.sandbox.read(case_id, res) is not None
        if not complete:
            add("UNVERIFIED_OUTCOME", "UNKNOWN", "Destination read incomplete: status UNKNOWN.",
                ["obligation", "destination"], request_id=t.request_id, resource=res)
        elif not present and j.decisions(case_id):
            add("MISSING_ACTION", "MISSING", _MISSING_MSG + " No receipt was recorded for this task.",
                ["obligation", "destination", "receipts"], request_id=t.request_id, resource=res, cause="UNKNOWN_CAUSE")
    # 3. receipts vs destination
    effect_refs = set()
    for e in j.effects(case_id):
        if e["external_ref"]:
            effect_refs.add(e["external_ref"])
        if e["claim_state"] in (EffectState.UNKNOWN.value, EffectState.CLAIMED.value):
            add("UNVERIFIED_OUTCOME", "UNKNOWN", f"{e['op']} {e['operation_key']}: the acknowledgement was lost and no "
                "readback proves the outcome yet.", ["receipts", "destination"], resource=e["operation_key"],
                decision_id=e["decision_id"])
        elif e["claim_state"] == EffectState.APPLIED.value and complete and e["external_ref"]:
            if relay.sandbox.read(case_id, e["external_ref"]) is None:
                add("UNVERIFIED_OUTCOME", "MISSING", f"Receipt says {e['external_ref']} was applied but the destination "
                    "has no such record.", ["receipts", "destination"], resource=e["external_ref"],
                    decision_id=e["decision_id"])
    # 4. destination records nobody asked for, and duplicates
    if complete:
        expected_vendors = {r["vendor_id"] for r in register.requests(j, case_id)}
        for sp in snap["suppliers"]:
            if f"supplier:{sp['supplier_id']}" not in effect_refs and sp["vendor_id"] not in expected_vendors:
                add("UNEXPECTED_ACTION", "UNEXPECTED", f"Supplier {sp['supplier_id']} ({sp['vendor_id']}) exists with no "
                    "obligation and no receipt.", ["destination", "obligation", "receipts"],
                    resource=f"supplier:{sp['supplier_id']}")
        for t, prefix in (("orders", "order:"), ("holds", "hold:"), ("notices", "notice:")):
            for row in snap[t]:
                rid = prefix + row[{"orders": "po_id", "holds": "hold_id", "notices": "notice_id"}[t]]
                if rid not in effect_refs:
                    add("UNEXPECTED_ACTION", "UNEXPECTED", f"{rid} exists with no agent receipt.",
                        ["destination", "receipts"], resource=rid)
        active: dict[str, list] = defaultdict(list)
        for h in snap["holds"]:
            if h["status"] == "ACTIVE":
                active[h["po_id"]].append(h["hold_id"])
        for po, hs in active.items():
            if len(hs) > 1:
                add("DUPLICATE_ACTION", "DUPLICATE", f"{len(hs)} active holds reserve budget for {po}: {', '.join(hs)}.",
                    ["destination"], resource=f"order:{po}")
    for d in decs:
        if d["status"] == DecisionStatus.STALE.value:
            add("STALE_DECISION", "STALE", f"{d['verb']} {d['reason']} consumed evidence that has since been "
                "corrected; it may not feed new work.", ["receipts", "evidence"], decision_id=d["decision_id"])
    # 5. counterfactual obligations vs destination
    if sid:
        s = _sim_row(relay, case_id, sid)
        for r in s["result"]["rows"]:
            if r["assessment"] not in ("INVALIDATED", "REQUIRES_REVIEW"):
                continue
            if r["change_kind"] == "ADDED" and r["alternative"]["effect"]:
                op = r["alternative"]["effect"]
                vendor = op["payload"].get("vendor_id")
                if not complete:
                    add("UNVERIFIED_OUTCOME", "UNKNOWN", "Destination read incomplete: cannot tell whether the newly "
                        "required operation exists.", ["counterfactual", "destination"], resource=op["key"],
                        request_id=r["request_id"])
                elif op["op"] == "create_supplier" and vendor not in sup_by_vendor:
                    f = next((x for x in findings if x["kind"] == "MISSING_ACTION" and x.get("resource") == f"vendor:{vendor}"), None)
                    if f:
                        f["sources"] = sorted(set(f["sources"]) | {"counterfactual"})
                        f["counterfactual"] = {"decision_id": r["decision_id"], "was": r["recorded_reason"],
                                               "would_be": r["recomputed_reason"]}
                    else:
                        add("MISSING_ACTION", "MISSING", f"Under corrected evidence {op['op']} {vendor} is required and "
                            "the destination has none.", ["counterfactual", "destination"], resource=f"vendor:{vendor}",
                            decision_id=r["decision_id"], request_id=r["request_id"], cause="SUPPRESSED_BY_STALE_EVIDENCE")
            elif r["change_kind"] in ("REMOVED", "MODIFIED"):
                eff = r["original"]["effect"] or {}
                cur = relay.sandbox.read(case_id, eff["resource"]) if eff.get("resource") and complete else None
                live = cur and cur.get("status") in ("DRAFT", "ACTIVE", "SENT", "ISSUED", "APPROVED")
                if eff and eff.get("own") and complete and live:
                    add("INCORRECT_ACTION", "INCORRECT", f"{eff['resource']} is {cur['status']} but would not exist "
                        f"under corrected evidence ({r['recomputed_reason']}).", ["counterfactual", "destination", "receipts"],
                        resource=eff["resource"], decision_id=r["decision_id"], request_id=r["request_id"],
                        reversibility=r["reversibility"])
    counts: dict[str, int] = defaultdict(int)
    for f in findings:
        counts[f["kind"]] += 1
    return {"complete": complete, "error": snap.get("error"), "findings": findings, "counts": dict(counts),
            "simulation_id": sid}


# ====================================================================== recovery view
CLASSIFY = {StepAction.PAUSE_ORDER.value: "PAUSE", StepAction.RELEASE_HOLD.value: "RELEASE",
            StepAction.REGISTER_SUPPLIER.value: "CREATE_MISSING", StepAction.ESCALATE_NOTICE.value: "MANUAL_REVIEW"}
PERMISSION = {"PAUSE": "orders:pause", "RELEASE": "budget:release", "CREATE_MISSING": "suppliers:create (no purchase approval)",
              "MANUAL_REVIEW": "review_tasks:create"}
VERIFY = {"PAUSE": "read order back: status PAUSED, version +1, vendor unchanged",
          "RELEASE": "read hold back: RELEASED, version +1, same amount; recompute available budget",
          "CREATE_MISSING": "read supplier by vendor ID: present, terms match, purchase_approved = 0; original supplier kept",
          "MANUAL_REVIEW": "read notice: still SENT; review task OPEN for a person"}
RISK = {"PAUSE": "LOW", "RELEASE": "MEDIUM", "CREATE_MISSING": "LOW", "MANUAL_REVIEW": "HIGH"}


def recovery_view(relay: Relay, case_id: str, plan_id: str) -> dict[str, Any]:
    if relay.journal.plan(plan_id)["case_id"] != case_id:
        raise NotFound("plan not in this case")
    p = repair.plan_view(relay, plan_id)
    snapshot = p["snapshot"]
    steps = p["steps"]
    dependents: dict[str, list[str]] = defaultdict(list)
    for s in steps:
        for dep in s["preconditions"].get("depends_on", []):
            dependents[dep].append(s["step_id"])
    ops = []
    for s in steps:
        cls = CLASSIFY[s["action"]]
        pre = {k: v for k, v in s["preconditions"].items() if k != "depends_on"}
        des = {k: v for k, v in s["desired"].items() if k not in ("before", "why")}
        op, key, _ = repair._payload(s, case_id, snapshot["incident_id"])
        ops.append({"operation_id": s["step_id"], "classification": cls, "action": s["action"],
                    "decision_id": s["decision_id"], "target": s["resource"], "expected_version": s["expected_version"],
                    "required_state": pre, "before": s["desired"].get("before"), "desired_state": des,
                    "why": s["desired"].get("why"), "required_permission": PERMISSION[cls],
                    "approval": "operator approval bound to the plan digest", "verification": VERIFY[cls],
                    "idempotency_key": key, "depends_on": s["preconditions"].get("depends_on", []),
                    "required_by": dependents.get(s["step_id"], []), "risk": RISK[cls], "state": s["state"],
                    "executable": cls != "MANUAL_REVIEW", "verification_result": s["verification"]})
    no_action = [{"classification": "NO_ACTION", "decision_id": c["decision_id"], "target": c["resource"],
                  "version": c["version"], "why": c["why"]} for c in p.get("controls", []) if c.get("resource")]
    unsupported = [{"classification": "UNSUPPORTED", "decision_id": u.get("decision_id"),
                    "why": ", ".join(u.get("problems", [])), "current": u.get("current")} for u in p.get("unresolved", [])]
    return {"plan_id": plan_id, "case_id": case_id, "state": p["state"], "digest": p["digest"],
            "incident_id": snapshot.get("incident_id"),
            "case_rev": p["revision"], "correction_id": snapshot["correction_id"], "operations": ops,
            "executable": [o for o in ops if o["executable"]], "manual_review": [o for o in ops if not o["executable"]],
            "no_action": no_action, "unsupported": unsupported, "policy_notes": p.get("policy_notes", []),
            "approval_scope": "the full eligible plan (partial approval would break step dependencies)",
            "approved_by": p.get("approved_by"), "report": p.get("report"), "apply_count": p.get("apply_count")}


def refresh_plan(relay: Relay, case_id: str, plan_id: str) -> dict[str, Any]:
    """A plan made stale by an outside change is never patched: preview again from current state."""
    p = relay.journal.plan(plan_id)
    if p["case_id"] != case_id:
        raise NotFound("plan not in this case")
    if p["state"] in (PlanState.VERIFIED.value, PlanState.VERIFIED_WITH_REVIEW.value):
        raise Conflict("plan is already verified", code="PLAN_STATE")
    fresh = repair.preview(relay, case_id, p["correction_id"])
    with relay.journal.tx() as c:
        c.execute("UPDATE simulations SET plan_id=? WHERE case_id=? AND correction_id=?",
                  (fresh["plan_id"], case_id, p["correction_id"]))
    return recovery_view(relay, case_id, fresh["plan_id"])


# ====================================================================== verification + outcome
def verify(relay: Relay, case_id: str, plan_id: str) -> dict[str, Any]:
    """Independent check: fresh register scan, every step and control read back, discovery re-run."""
    p = relay.journal.plan(plan_id)
    if p["case_id"] != case_id:
        raise NotFound("plan not in this case")
    with case_lock(case_id):
        fresh = scanner.run_scan(relay.journal, relay.sandbox, case_id, trigger="verify")
        check = repair._verify_all(relay, case_id, p)
    return outcome(relay, case_id, plan_id) | {"fresh_scan": {"scan_id": fresh["scan_id"], "complete": fresh["complete"],
                                                                "counts": fresh["counts"]},
                                                 "checks": check["checks"], "postconditions_ok": check["ok"]}


def _sim_for_plan(relay: Relay, case_id: str, plan_id: str) -> Optional[dict[str, Any]]:
    p = relay.journal.plan(plan_id)
    with relay.journal.connect() as c:
        r = c.execute("SELECT simulation_id FROM simulations WHERE case_id=? AND correction_id=?",
                      (case_id, p["correction_id"])).fetchone()
    return _sim_row(relay, case_id, r[0]) if r else None


def outcome(relay: Relay, case_id: str, plan_id: str) -> dict[str, Any]:
    j = relay.journal
    p = j.plan(plan_id)
    rv = recovery_view(relay, case_id, plan_id)
    s = _sim_for_plan(relay, case_id, plan_id)
    snap = relay.sandbox.snapshot(case_id)
    reg = register.requests(j, case_id)
    rows = {r["request_id"]: r for r in (s["result"]["rows"] if s else [])}
    original_ob, corrected_ob = [], []
    for t in relay.tasks(case_id):
        expect = {"ensure_supplier": "supplier", "draft_po": f"draft {t.po_id}", "reserve": f"hold {t.hold_id}",
                  "notice": f"notice {t.notice_id}"}[t.task]
        original_ob.append({"request_id": t.request_id, "task": t.task, "expects": expect})
        r = rows.get(t.request_id)
        if r and r["alternative"]["outcome"]:
            alt = r["alternative"]
            corrected_ob.append({"request_id": t.request_id, "task": t.task,
                                 "expects": (f"{alt['effect']['op']} {alt['effect']['payload'].get('vendor_id', '')}".strip()
                                             if alt["effect"] else f"no operation ({r['recomputed_reason']})"),
                                 "changed": r["change_kind"] != "UNCHANGED"})
        else:
            corrected_ob.append({"request_id": t.request_id, "task": t.task, "expects": expect, "changed": False})
    rep = p["report"]
    started = p["approved_at"]
    finished = (rep or {}).get("at")
    recovered = [o for o in rv["operations"] if o["state"] == StepState.VERIFIED.value]
    exceptions = [o for o in rv["operations"] if o["state"] == StepState.OPEN_REVIEW.value] + rv["unsupported"]
    disc = discover(relay, case_id)
    return {"plan_id": plan_id, "state": p["state"], "simulation_id": s["simulation_id"] if s else None,
            "register_obligations": [{"request_id": r["request_id"], "vendor_id": r["vendor_id"], "alias": r["alias"],
                                      "present": relay.sandbox.supplier_for_vendor(case_id, r["vendor_id"]) is not None}
                                     for r in reg],
            "original_obligations": original_ob, "corrected_obligations": corrected_ob,
            "actual_state": {k: snap[k] for k in ("suppliers", "orders", "holds", "notices", "review_tasks")},
            "recovered": recovered, "untouched": rv["no_action"], "exceptions": exceptions,
            "financial": {"opening": rupees(snap["opening_paise"]),
                          "available_before": rupees(s["result"]["available_paise"]) if s else None,
                          "available_after": rupees(snap["available_paise"]), "available_after_paise": snap["available_paise"],
                          "available_before_paise": s["result"]["available_paise"] if s else None},
            "duration_s": round(finished - started, 3) if started and finished else None,
            "report": rep, "replay": (rep or {}).get("replay"),
            "duplicates": sum(1 for f in disc["findings"] if f["kind"] == "DUPLICATE_ACTION"),
            "open_findings": disc["counts"]}


# ====================================================================== external evidence (Crustdata)
def investigate(relay: Relay, case_id: str, fact_key: Optional[str], name: Optional[str], domain: Optional[str],
                company_id: Optional[str], live: bool) -> dict[str, Any]:
    """Public identity evidence beside internal evidence. Advisory only: a public match is never a legal
    identity or a purchase approval, and it never changes an internal mapping by itself."""
    import evidence as ext
    ensure_schema(relay)
    j = relay.journal
    j.case(case_id)
    if not (name or domain or company_id):
        raise Invalid("a public company name, domain or Crustdata company ID is required")
    res = ext.lookup(name, domain, live=live, company_id=company_id)
    alias = fact_key.split(":", 1)[1] if fact_key and fact_key.startswith("alias:") else None
    internal = j.fact(case_id, fact_key)["value"] if fact_key and j.fact(case_id, fact_key) else None
    reg = next((r for r in register.requests(j, case_id) if r["alias"] == alias), None) if alias else None
    agent = None
    if fact_key:
        cons = [c for c in _consumers(relay, case_id, fact_key) if c["verb"] == "ensure_supplier"]
        if cons:
            d = j.decision(cons[-1]["decision_id"])
            agent = {"decision_id": d["decision_id"], "vendor_id": (d["outcome"] or {}).get("vendor_id"),
                     "supplier_id": (d["outcome"] or {}).get("supplier_id"), "disposition": d["disposition"]}
    cmp = ext.compare(res.get("candidates", []), reg or {})
    flags = []
    if reg and internal and internal.get("vendor_id") != reg["vendor_id"]:
        flags.append({"kind": "INTERNAL_MAPPING_DISAGREES_WITH_REGISTER",
                      "detail": f"{fact_key} -> {internal.get('vendor_id')}, register {reg['request_id']} -> {reg['vendor_id']}"})
    if cmp.get("advisory") == "MISMATCH":
        flags.append({"kind": "PUBLIC_EVIDENCE_DISAGREES", "detail": "top public candidate's domain differs from the register"})
    eid = new_id("ext")
    with j.tx() as c:
        c.execute("INSERT INTO external_evidence VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (eid, case_id, fact_key, res.get("source"), res.get("label"),
                   canonical({"name": name, "domain": domain, "company_id": company_id}), res.get("status"),
                   canonical(res.get("candidates", [])), time.time(), canonical(cmp)))
        j.event(c, case_id, "investigate", {"source": res.get("source"), "status": res.get("status")})
    return {"evidence_id": eid, "lookup": res, "internal_identity": internal, "agent_resolved": agent,
            "register_identity": reg, "comparison": cmp, "flags": flags,
            "can_preview": bool(flags and fact_key and reg),
            "suggested": {"fact_key": fact_key, "proposed": {"vendor_id": reg["vendor_id"]},
                          "source_ref": reg["source_ref"]} if flags and reg else None,
            "note": "Public evidence is advisory. It never equals legal identity or purchase approval, and Relay "
                    "changes an internal mapping only after a person confirms a simulated correction."}
