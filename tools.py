"""Trusted dispatcher: binds actor and case, captures reads as handles, validates proposals,
persists the decision before any write, calls the allowed adapter once, and reads back.

Workers (scripted or model-driven) only ever see this interface:
    start_run, read_fact, read_decision, read_budget, propose, record_no_proposal, finish_run
"""
from __future__ import annotations

import sqlite3
import time
from typing import Any, Optional

from contracts import (PROMPT_TEMPLATE_VERSION, RULE_VERSIONS, TOOLS_BY_ROLE, Conflict, DecisionStatus,
                       Denied, Disposition, EdgeKind, EffectState, Invalid, Mode, NotFound, Role, Scenario,
                       TaskInput, canonical, digest)
from journal import Journal, case_lock, loads, new_id
from rules import RULES
from sandbox import LostAck, Sandbox, WriteFailed

READ_SCOPES = {
    Role.SOURCING: ("alias:",),
    Role.PURCHASING: ("policy:",),
    Role.FINANCE: (),
}
ALLOWED_ARGS = {
    "ensure_supplier": {"terms"},
    "draft_po": {"po_id", "amount_paise"},
    "reserve": {"hold_id"},
    "simulate_notice": {"notice_id"},
}
MAX_PROPOSALS_PER_RUN = 3


class Relay:
    """One process-wide object: journal + sandbox + dispatcher."""

    def __init__(self, journal_path: str, dest_path: str):
        self.journal = Journal(journal_path)
        self.sandbox = Sandbox(dest_path)
        import register, scan
        register.ensure_schema(self.journal)
        scan.ensure_schema(self.journal)

    # ================================================================== cases
    def create_case(self, scenario: Scenario, label: Optional[str] = None, case_id: Optional[str] = None) -> str:
        j = self.journal
        with j.tx() as c:
            n = j.next_seq(c, "case")
        case_id = case_id or f"{scenario.name}-{n:03d}"
        j.create_case(case_id, scenario.name, label or f"Case {scenario.name} #{n}", scenario.opening_budget_paise,
                      scenario.model_dump(mode="json"))
        import register
        register.import_register(j, case_id, scenario)       # frozen R1, separate from worker facts
        with j.tx() as c:
            for f in scenario.facts:
                j.append_fact(c, case_id, f.key, f.value, f.source_ref, f.reviewer, f.reason)
        self.sandbox.open_case(case_id, scenario.opening_budget_paise)
        return case_id

    def tasks(self, case_id: str) -> list[TaskInput]:
        inputs = self.journal.case(case_id)["inputs"]
        return [TaskInput(**t) for t in inputs["tasks"]]

    # ================================================================== runs & goals
    def start_run(self, case_id: str, task: TaskInput, mode: Mode = Mode.SCRIPTED, parent_run: Optional[str] = None,
                  model: Optional[str] = None, prompt_version: str = PROMPT_TEMPLATE_VERSION) -> dict[str, Any]:
        """Assign a durable goal (by stable business request ID) before any model call; new run per invocation."""
        j = self.journal
        j.case(case_id)
        with j.tx() as c:
            g = c.execute("SELECT goal_id FROM goals WHERE case_id=? AND request_id=?",
                          (case_id, task.request_id)).fetchone()
            if g:
                goal_id = g[0]
            else:
                goal_id = new_id("goal")
                c.execute("INSERT INTO goals VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                          (goal_id, case_id, task.role.value, task.task, task.alias, task.terms, task.amount_paise,
                           task.request_id, canonical(task.model_dump(mode="json")), "OPEN", time.time()))
            run_id = new_id("run")
            c.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
                      (run_id, case_id, goal_id, parent_run, task.role.value, mode.value, model, prompt_version,
                       time.time(), None, "RUNNING"))
            j.event(c, case_id, "run_started", {"run_id": run_id, "goal_id": goal_id, "role": task.role.value})
        return {"goal_id": goal_id, "run_id": run_id}

    def finish_run(self, run_id: str, status: str = "DONE") -> None:
        with self.journal.tx() as c:
            c.execute("UPDATE runs SET ended_at=?, status=? WHERE run_id=?", (time.time(), status, run_id))

    def _run(self, c: sqlite3.Connection, run_id: str) -> dict[str, Any]:
        r = c.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if not r:
            raise NotFound(f"unknown run {run_id}")
        return dict(r)

    # ================================================================== reads -> handles
    def _handle(self, c, run: dict, node: str, rev: int, kind: str, value: Any) -> dict[str, Any]:
        hid = new_id("h")
        c.execute("INSERT INTO handles VALUES (?,?,?,?,?,?,?,?,?)",
                  (hid, run["case_id"], run["run_id"], run["goal_id"], node, rev, kind, canonical(value), time.time()))
        return {"handle": hid, "node": node, "revision": rev, "value": value}

    def read_fact(self, run_id: str, fact_key: str) -> dict[str, Any]:
        j = self.journal
        with j.tx() as c:
            run = self._run(c, run_id)
            role = Role(run["role"])
            if not fact_key.startswith(READ_SCOPES.get(role, ())):
                raise Denied(f"{role.value} may not read {fact_key}", code="READ_SCOPE")
            h = c.execute("SELECT revision FROM heads WHERE case_id=? AND fact_key=?",
                          (run["case_id"], fact_key)).fetchone()
            if not h:
                raise Invalid(f"unknown fact {fact_key}", code="UNKNOWN_FACT")
            row = c.execute("SELECT value FROM facts WHERE case_id=? AND fact_key=? AND revision=?",
                            (run["case_id"], fact_key, h[0])).fetchone()
            return self._handle(c, run, f"fact:{fact_key}", h[0], "fact", loads(row[0]))

    def _current_decision(self, c, case_id: str, request_id: str) -> Optional[dict[str, Any]]:
        g = c.execute("SELECT goal_id FROM goals WHERE case_id=? AND request_id=?", (case_id, request_id)).fetchone()
        if not g:
            return None
        rows = c.execute("SELECT * FROM decisions WHERE case_id=? AND goal_id=? ORDER BY seq DESC",
                         (case_id, g[0])).fetchall()
        for r in rows:
            if r["status"] in (DecisionStatus.SUPERSEDED.value,):
                continue
            return self.journal._dec(r)
        return None

    def read_decision(self, run_id: str, request_id: str) -> Optional[dict[str, Any]]:
        """Handle to the latest verified fulfilment of another goal. Stale decisions cannot be consumed."""
        with self.journal.tx() as c:
            run = self._run(c, run_id)
            d = self._current_decision(c, run["case_id"], request_id)
            if d is None:
                return None
            if d["status"] in (DecisionStatus.STALE.value, DecisionStatus.REMEDIATED.value):
                raise Denied(f"parent decision is {d['status'].lower()} after a correction", code="STALE_INPUT",
                             decision_id=d["decision_id"])
            eff = None
            if d["effect_id"]:
                e = c.execute("SELECT claim_state, observed FROM effects WHERE effect_id=?", (d["effect_id"],)).fetchone()
                eff = {"state": e[0], "observed": loads(e[1])}
            value = {"decision_id": d["decision_id"], "disposition": d["disposition"], "outcome": d["outcome"],
                     "effect": eff}
            return self._handle(c, run, f"dec:{d['decision_id']}", 0, "decision", value)

    def read_budget(self, run_id: str) -> dict[str, Any]:
        avail = None
        with self.journal.tx() as c:
            run = self._run(c, run_id)
            avail = self.sandbox.available(run["case_id"])
            snap_writes = self.sandbox.snapshot(run["case_id"])["writes"]
            return self._handle(c, run, "obs:budget", snap_writes, "observation", {"available_paise": avail})

    # ================================================================== proposals
    def record_stop(self, run_id: str, reason: str, disposition: Disposition = Disposition.REVIEW,
                    verb: str = "none") -> dict[str, Any]:
        """A worker could not form a valid proposal (unknown alias, stale parent...). Still a receipt."""
        return self._record(run_id, verb=verb, args={}, inputs={"values": {}, "sources": {}}, edges=[],
                            result={"disposition": disposition.value, "reason": reason,
                                    "outcome": {"eligible": False, "effect": "none"}, "op": None},
                            tool_call_id=None, evidence=[])

    def record_no_proposal(self, run_id: str, claim: str = "") -> dict[str, Any]:
        """The worker produced no tool call (or only claimed success). Never mark the goal fulfilled."""
        return self._record(run_id, verb="none", args={}, inputs={"values": {}, "sources": {}}, edges=[],
                            result={"disposition": Disposition.NO_PROPOSAL.value, "reason": "NO_TOOL_CALL",
                                    "outcome": {"claim": claim[:200], "eligible": False, "effect": "none"}, "op": None},
                            tool_call_id=None, evidence=[])

    def propose(self, run_id: str, tool: str, args: dict[str, Any], handles: list[str],
                tool_call_id: Optional[str] = None, reason_code: str = "") -> dict[str, Any]:
        j = self.journal
        with case_lock(self._case_of_run(run_id)):
            with j.tx() as c:
                run = self._run(c, run_id)
                goal = dict(c.execute("SELECT * FROM goals WHERE goal_id=?", (run["goal_id"],)).fetchone())
                c.execute("UPDATE runs SET proposals=proposals+1 WHERE run_id=?", (run_id,))
                count = run["proposals"] + 1
                hrows = {h: c.execute("SELECT * FROM handles WHERE handle_id=?", (h,)).fetchone() for h in handles}
            role = Role(run["role"])
            task = TaskInput(**loads(goal["payload"]))

            def review(reason: str, disp: Disposition = Disposition.REVIEW) -> dict[str, Any]:
                return self._record(run_id, tool, args, {"values": {}, "sources": {}}, [],
                                    {"disposition": disp.value, "reason": reason,
                                     "outcome": {"eligible": False, "effect": "none"}, "op": None},
                                    tool_call_id, list(handles), reason_code)

            # ---- policy checks in code, before any write
            if count > MAX_PROPOSALS_PER_RUN:
                return review("LOOP_LIMIT", Disposition.DENY)
            if tool not in TOOLS_BY_ROLE.get(role, set()):
                return review("UNAUTHORIZED_ROLE", Disposition.DENY)
            if tool not in RULE_VERSIONS:
                return review("UNKNOWN_TOOL", Disposition.DENY)
            extra = set(args) - ALLOWED_ARGS[tool]
            if extra:
                return review("UNTRUSTED_ARGUMENT")
            for h, row in hrows.items():
                if row is None or row["case_id"] != run["case_id"]:
                    return review("INVALID_HANDLE")
                if row["run_id"] != run_id or row["goal_id"] != run["goal_id"]:
                    return review("HANDLE_NOT_BOUND_TO_RUN")
            bound = {row["node"]: dict(row) | {"value": loads(row["value"])} for row in hrows.values()}
            try:
                values, sources, edges = self._inputs(run, task, tool, args, bound)
            except _Review as r:
                return review(r.reason, r.disposition)
            result = RULES[RULE_VERSIONS[tool]](values)
            return self._record(run_id, tool, args, {"values": values, "sources": sources}, edges, result,
                                tool_call_id, list(handles), reason_code)

    def _case_of_run(self, run_id: str) -> str:
        with self.journal.connect() as c:
            r = c.execute("SELECT case_id FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if not r:
            raise NotFound(f"unknown run {run_id}")
        return r[0]

    def _inputs(self, run, task: TaskInput, tool: str, args: dict, bound: dict[str, dict]):
        """Resolve mandatory inputs from server-side handles. Returns (values, sources, edges)."""
        case_id = run["case_id"]
        values: dict[str, Any] = {}
        sources: dict[str, Any] = {}
        edges: list[tuple[str, int, str, str]] = []   # (node, rev, kind, field)
        used: set[str] = set()

        def need(prefix: str) -> dict:
            hs = [b for n, b in bound.items() if n.startswith(prefix)]
            if not hs:
                raise _Review("MISSING_INPUT")
            return hs[-1]

        if tool == "ensure_supplier":
            if args.get("terms") != task.terms:
                raise _Review("TERMS_NOT_REQUESTED")
            h = need("fact:alias:")
            if h["node"] != f"fact:alias:{task.alias}":
                raise _Review("EVIDENCE_SCOPE_MISMATCH")
            vendor = h["value"].get("vendor_id")
            values.update(vendor_id=vendor, terms=args["terms"])
            sources["vendor_id"] = {"node": h["node"], "revision": h["node_revision"], "field": "vendor_id"}
            edges.append((h["node"], h["node_revision"], EdgeKind.HARD.value, "vendor_id"))
            used.add(h["node"])
            # dispatcher-observed prior effect for the same business key (hard dependency)
            existing = self._applied_effect(case_id, f"supplier:{vendor}")
            if existing:
                values["existing"] = {"supplier_id": existing["observed"].get("supplier_id"),
                                      "terms": existing["payload"]["terms"], "effect_id": existing["effect_id"]}
                sources["existing"] = {"node": f"dec:{existing['decision_id']}", "revision": 0, "field": "effect"}
                edges.append((f"dec:{existing['decision_id']}", 0, EdgeKind.HARD.value, "effect.supplier_id"))
            else:
                values["existing"] = None
        elif tool in ("draft_po",):
            h = need("dec:")
            p = need("fact:policy:")
            self._check_fresh(h)
            sup = h["value"]
            eff = sup.get("effect") or {}
            supplier_id = (sup.get("outcome") or {}).get("supplier_id") or (eff.get("observed") or {}).get("supplier_id")
            eligible = sup["disposition"] in ("EXECUTE", "REUSE") and (
                sup["disposition"] == "REUSE" or (eff.get("state") == EffectState.APPLIED.value))
            values["supplier"] = {"vendor_id": (sup.get("outcome") or {}).get("vendor_id"), "supplier_id": supplier_id,
                                  "eligible": eligible}
            values["approved_vendors"] = p["value"].get("approved_vendors")
            values["policy_version"] = p["value"].get("version")
            values.update(po_id=args.get("po_id", task.po_id), amount_paise=args.get("amount_paise", task.amount_paise),
                          request_id=task.request_id)
            if values["po_id"] != task.po_id or values["amount_paise"] != task.amount_paise:
                raise _Review("ARGS_DIFFER_FROM_TASK")
            sources["supplier"] = {"node": h["node"], "revision": 0, "field": "outcome.vendor_id"}
            sources["approved_vendors"] = {"node": p["node"], "revision": p["node_revision"], "field": "approved_vendors"}
            edges += [(h["node"], 0, EdgeKind.HARD.value, "outcome.vendor_id"),
                      (p["node"], p["node_revision"], EdgeKind.HARD.value, "approved_vendors")]
            used |= {h["node"], p["node"]}
        elif tool in ("reserve", "simulate_notice"):
            hs = [b for n, b in bound.items() if n.startswith("dec:")]
            if not hs:
                parent = self.journal.goal_by_request(case_id, task.order_request or "")
                if parent is None or not self._has_decision(case_id, parent["goal_id"]):
                    raise _Review("AWAITING_PARENT", Disposition.WAIT)
                raise _Review("MISSING_INPUT")
            h = hs[-1]
            self._check_fresh(h)
            dv = h["value"]
            eff = dv.get("effect") or {}
            obs = eff.get("observed") or {}
            eligible = (dv["disposition"] == "EXECUTE" and eff.get("state") == EffectState.APPLIED.value
                        and obs.get("status") == "DRAFT")
            o = dv.get("outcome") or {}
            values["order"] = {"po_id": o.get("po_id"), "vendor_id": o.get("vendor_id"),
                               "amount_paise": o.get("amount_paise"), "eligible": eligible}
            sources["order"] = {"node": h["node"], "revision": 0, "field": "outcome"}
            edges.append((h["node"], 0, EdgeKind.HARD.value, "outcome.po_id"))
            used.add(h["node"])
            if tool == "reserve":
                b = need("obs:budget")
                values["available_paise"] = b["value"]["available_paise"]
                values["hold_id"] = args.get("hold_id", task.hold_id)
                if values["hold_id"] != task.hold_id:
                    raise _Review("ARGS_DIFFER_FROM_TASK")
                sources["available_paise"] = {"node": b["node"], "revision": b["node_revision"], "field": "available_paise"}
                edges.append((b["node"], b["node_revision"], EdgeKind.HARD.value, "available_paise"))
                used.add(b["node"])
            else:
                values["notice_id"] = args.get("notice_id", task.notice_id)
                if values["notice_id"] != task.notice_id:
                    raise _Review("ARGS_DIFFER_FROM_TASK")
        # Context the worker saw but no rule consumed: possible influence only.
        for n, b in bound.items():
            if n not in used:
                edges.append((n, b["node_revision"], EdgeKind.POSSIBLE.value, "*"))
        return values, sources, edges

    def _check_fresh(self, h: dict) -> None:
        did = h["node"].split(":", 1)[1]
        d = self.journal.decision(did)
        if d["status"] == DecisionStatus.STALE.value:
            raise _Review("STALE_INPUT", Disposition.DENY)

    def _has_decision(self, case_id: str, goal_id: str) -> bool:
        with self.journal.connect() as c:
            return c.execute("SELECT 1 FROM decisions WHERE case_id=? AND goal_id=? AND disposition IN ('EXECUTE','REUSE')",
                             (case_id, goal_id)).fetchone() is not None

    def _applied_effect(self, case_id: str, key: str) -> Optional[dict[str, Any]]:
        with self.journal.connect() as c:
            r = c.execute("SELECT * FROM effects WHERE case_id=? AND operation_key=?", (case_id, key)).fetchone()
        if r and r["claim_state"] == EffectState.APPLIED.value:
            return dict(r) | {"payload": loads(r["payload"]), "observed": loads(r["observed"])}
        return None

    # ================================================================== record + execute
    def _record(self, run_id: str, verb: str, args: dict, inputs: dict, edges: list, result: dict,
                tool_call_id: Optional[str], evidence: list[str], reason_code: str = "") -> dict[str, Any]:
        j = self.journal
        with j.tx() as c:
            run = self._run(c, run_id)
            case_id = run["case_id"]
            did = new_id("dec")
            seq = j.next_seq(c, "seq")
            attempt_id = new_id("att")
            disp = result["disposition"]
            prior = None
            if disp == Disposition.REUSE.value:
                prior = inputs["values"].get("existing", {}).get("effect_id")
            policy_version = inputs["values"].get("policy_version")
            c.execute("INSERT INTO decisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (did, seq, case_id, run["goal_id"], run_id, attempt_id, tool_call_id or new_id("call"),
                       run["role"], verb, canonical(args), canonical(inputs), RULE_VERSIONS.get(verb, "none"),
                       policy_version, disp, result["reason"], prior, prior, canonical(result["outcome"]),
                       DecisionStatus.CURRENT.value, None, run["mode"], run["prompt_version"],
                       canonical({"handles": evidence, "reason_code": reason_code}), None, time.time()))
            for node, rev, kind, field in edges:
                c.execute("INSERT INTO edges (case_id, src, src_revision, dst, kind, field_path) VALUES (?,?,?,?,?,?)",
                          (case_id, node, rev, f"dec:{did}", kind, field))
            j.event(c, case_id, "decision", {"decision_id": did, "verb": verb, "disposition": disp,
                                             "reason": result["reason"]})
            op = result.get("op")
            effect_id = None
            if disp == Disposition.EXECUTE.value and op:
                key = op["key"]
                effect_id = new_id("eff")
                try:
                    # Claim once. The unique (case, operation_key) constraint arbitrates races.
                    c.execute("INSERT INTO effects VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                              (effect_id, case_id, key, op["op"], canonical(op["payload"]), digest(op["payload"]),
                               EffectState.CLAIMED.value, None, None, None, did, j.next_seq(c, "seq")))
                    c.execute("UPDATE decisions SET effect_id=? WHERE decision_id=?", (effect_id, did))
                except sqlite3.IntegrityError:
                    other = c.execute("SELECT * FROM effects WHERE case_id=? AND operation_key=?", (case_id, key)).fetchone()
                    effect_id = None
                    if other["payload_digest"] == digest(op["payload"]):
                        c.execute("UPDATE decisions SET disposition='REUSE', reason='SAME_KEY_CONCURRENT_CLAIM', "
                                  "effect_id=?, prior_effect_id=? WHERE decision_id=?",
                                  (other["effect_id"], other["effect_id"], did))
                        c.execute("INSERT INTO edges (case_id, src, src_revision, dst, kind, field_path) VALUES (?,?,?,?,?,?)",
                                  (case_id, f"dec:{other['decision_id']}", 0, f"dec:{did}", EdgeKind.HARD.value, "effect"))
                    else:
                        c.execute("UPDATE decisions SET disposition='DENY', reason='PAYLOAD_CONFLICT' WHERE decision_id=?",
                                  (did,))
            cur = c.execute("SELECT disposition FROM decisions WHERE decision_id=?", (did,)).fetchone()[0]
            if effect_id:
                goal_status = "IN_FLIGHT"   # dispatch sets FULFILLED or UNRESOLVED after readback
            else:
                goal_status = {"REUSE": "FULFILLED", "WAIT": "WAITING"}.get(cur, "OPEN")
            c.execute("UPDATE goals SET status=? WHERE goal_id=?", (goal_status, run["goal_id"]))
        if effect_id:
            self._dispatch(case_id, did, effect_id, op, tool_call_id)
        return self.receipt(did)

    def _dispatch(self, case_id: str, did: str, effect_id: str, op: dict, tool_call_id: Optional[str]) -> None:
        """Committed claim -> sandbox call -> readback. A lost reply leaves UNKNOWN; never retry blindly."""
        j = self.journal
        key = f"{case_id}|{op['key']}"
        try:
            resp = self.sandbox.apply(case_id, key, op["op"], op["payload"])
            outcome, state = "APPLIED", EffectState.APPLIED
        except LostAck as e:
            resp, outcome, state = {"error": str(e)}, "UNKNOWN", EffectState.UNKNOWN
        except Conflict as e:
            resp, outcome, state = {"error": str(e), **e.detail}, "CONFLICT", EffectState.CONFLICT
        except WriteFailed as e:
            resp, outcome, state = {"error": str(e)}, "FAILED", EffectState.FAILED
        observed, ver, ref = None, None, None
        if state == EffectState.APPLIED:
            observed = self.sandbox.read(case_id, resp["resource"])
            ref, ver = resp["resource"], (observed or {}).get("version")
            if not observed or not _matches(op["payload"], observed):
                state, outcome = EffectState.UNKNOWN, "READBACK_MISMATCH"
        with j.tx() as c:
            c.execute("UPDATE effects SET claim_state=?, external_ref=?, observed=?, observed_version=? WHERE effect_id=?",
                      (state.value, ref, canonical(observed) if observed else None, ver, effect_id))
            c.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?)",
                      (new_id("try"), case_id, effect_id, did, tool_call_id, outcome, canonical(resp), time.time()))
            gid = c.execute("SELECT goal_id FROM decisions WHERE decision_id=?", (did,)).fetchone()[0]
            c.execute("UPDATE goals SET status=? WHERE goal_id=?",
                      ("FULFILLED" if state == EffectState.APPLIED else "UNRESOLVED", gid))
            j.event(c, case_id, "effect", {"decision_id": did, "state": state.value, "ref": ref})

    def reconcile(self, case_id: str) -> list[dict[str, Any]]:
        """Recover CLAIMED/UNKNOWN effects from destination proof: applied key + current record."""
        out = []
        for e in self.journal.effects(case_id):
            if e["claim_state"] not in (EffectState.CLAIMED.value, EffectState.UNKNOWN.value):
                continue
            proof = self.sandbox.applied(f"{case_id}|{e['operation_key']}")
            if proof and proof["payload_digest"] == e["payload_digest"]:
                resource = proof["response"]["resource"]
                observed = self.sandbox.read(case_id, resource)
                if observed and _matches(e["payload"], observed):
                    with self.journal.tx() as c:
                        c.execute("UPDATE effects SET claim_state='APPLIED', external_ref=?, observed=?, "
                                  "observed_version=? WHERE effect_id=?",
                                  (resource, canonical(observed), observed["version"], e["effect_id"]))
                        c.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?)",
                                  (new_id("try"), case_id, e["effect_id"], e["decision_id"], None, "RECONCILED",
                                   canonical(proof["response"]), time.time()))
                        gid = c.execute("SELECT goal_id FROM decisions WHERE decision_id=?", (e["decision_id"],)).fetchone()[0]
                        c.execute("UPDATE goals SET status='FULFILLED' WHERE goal_id=?", (gid,))
                    out.append({"effect_id": e["effect_id"], "result": "RECONCILED", "resource": resource})
                    continue
            out.append({"effect_id": e["effect_id"], "result": "UNRESOLVED",
                        "why": "no matching destination receipt" if not proof else "receipt does not match payload"})
        return out

    # ================================================================== receipts
    def receipt(self, decision_id: str) -> dict[str, Any]:
        j = self.journal
        d = j.decision(decision_id)
        eff = j.effect(d["effect_id"]) if d["effect_id"] else None
        with j.connect() as c:
            ins = [dict(r) for r in c.execute("SELECT * FROM edges WHERE dst=?", (f"dec:{decision_id}",))]
            goal = dict(c.execute("SELECT * FROM goals WHERE goal_id=?", (d["goal_id"],)).fetchone())
            atts = [dict(r) | {"response": loads(r["response"])}
                    for r in c.execute("SELECT * FROM attempts WHERE decision_id=? ORDER BY at", (decision_id,))]
        readback = None
        if eff and eff.get("external_ref"):
            readback = self.sandbox.read(d["case_id"], eff["external_ref"])
        return {"decision_id": decision_id, "seq": d["seq"], "goal_id": d["goal_id"], "request_id": goal["request_id"],
                "goal_status": goal["status"], "run_id": d["run_id"], "attempt_id": d["attempt_id"],
                "tool_call_id": d["tool_call_id"], "role": d["role"], "verb": d["verb"], "args": d["args"],
                "inputs": d["inputs"], "rule_version": d["rule_version"], "policy_version": d["policy_version"],
                "disposition": d["disposition"], "reason": d["reason"], "outcome": d["outcome"], "status": d["status"],
                "superseded_by": d["superseded_by"], "mode": d["mode"], "prompt_version": d["prompt_version"],
                "evidence": d["evidence"], "inbound_edges": ins, "effect": eff, "attempts": atts,
                "readback": readback, "prior_effect_id": d["prior_effect_id"], "repair_step": d["repair_step"]}


class _Review(Exception):
    def __init__(self, reason: str, disposition: Disposition = Disposition.REVIEW):
        self.reason, self.disposition = reason, disposition


def _matches(payload: dict, observed: dict) -> bool:
    for k, v in payload.items():
        if k in observed and observed[k] != v:
            return False
    return True
