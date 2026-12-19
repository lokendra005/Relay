"""Independent verification: approved register vs. one consistent destination snapshot.

compare() is pure and never looks at receipts or the worker alias table. Receipts are attached
afterwards, by request ID, only to *explain* a finding; they can never change its status.
"""
from __future__ import annotations

import time
from collections import defaultdict
from typing import Any, Optional

import register
from contracts import FindingStatus as F, canonical
from journal import Journal, loads, new_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (scan_id TEXT PRIMARY KEY, case_id TEXT, batch_id TEXT, register_revision TEXT,
  started_at REAL, ended_at REAL, dest_revision INTEGER, complete INTEGER, error TEXT, counts TEXT, trigger TEXT,
  seq INTEGER);
CREATE TABLE IF NOT EXISTS findings (finding_id TEXT PRIMARY KEY, scan_id TEXT, case_id TEXT, request_id TEXT,
  status TEXT, reason TEXT, expected TEXT, observed TEXT, decision_id TEXT, cause_status TEXT, explanation TEXT,
  repairable INTEGER);
CREATE INDEX IF NOT EXISTS findings_scan ON findings (scan_id);
"""


def ensure_schema(j: Journal) -> None:
    with j.connect() as c:
        c.executescript(SCHEMA)


# ====================================================================== pure comparison
def compare(requests: list[dict[str, Any]], snapshot: dict[str, Any]) -> dict[str, Any]:
    """One status per approved request. Join by canonical vendor ID only, never by display name."""
    expected_ids = {r["vendor_id"] for r in requests if r.get("vendor_id")}
    if not snapshot.get("complete"):
        rows = [{"request_id": r["request_id"], "status": F.UNKNOWN.value,
                 "reason": "INCOMPLETE_READ", "expected": _exp(r), "observed": []} for r in requests]
        return {"complete": False, "findings": rows, "counts": _counts(rows, expected_ids, None)}
    index: dict[str, list[dict]] = defaultdict(list)
    for s in snapshot["suppliers"]:
        index[s["vendor_id"]].append(s)
    terms_by_vendor: dict[str, set] = defaultdict(set)
    for r in requests:
        if r.get("vendor_id"):
            terms_by_vendor[r["vendor_id"]].add(r["terms"])
    out = []
    for r in requests:
        v = r.get("vendor_id")
        obs = [{"supplier_id": s["supplier_id"], "vendor_id": s["vendor_id"], "terms": s["terms"],
                "version": s["version"]} for s in index.get(v, [])] if v else []
        if not v:
            st, why = F.UNKNOWN, "AMBIGUOUS_IDENTITY"
        elif len(terms_by_vendor[v]) > 1:
            st, why = F.CONFLICT, "REGISTER_TERMS_CONFLICT"
        elif not obs:
            st, why = F.MISSING, "NO_SUPPLIER_FOR_VENDOR"
        elif len(obs) > 1:
            st, why = F.CONFLICT, "MULTIPLE_SUPPLIER_ROWS"
        elif obs[0]["terms"] != r["terms"]:
            st, why = F.CONFLICT, "TERMS_MISMATCH"
        else:
            st, why = F.VERIFIED, "EXACT_MATCH"
        out.append({"request_id": r["request_id"], "status": st.value, "reason": why, "expected": _exp(r),
                    "observed": obs})
    return {"complete": True, "findings": out, "counts": _counts(out, expected_ids, snapshot)}


def _exp(r: dict) -> dict[str, Any]:
    return {"vendor_id": r.get("vendor_id"), "terms": r["terms"], "alias": r.get("alias"),
            "legal_name": r.get("legal_name"), "source_ref": r["source_ref"], "approval": r.get("approval")}


def _counts(rows: list[dict], expected_ids: set, snapshot: Optional[dict]) -> dict[str, Any]:
    c = {s.value: 0 for s in F}
    for r in rows:
        c[r["status"]] += 1
    present = None
    unrelated = None
    if snapshot is not None:
        vendors = {s["vendor_id"] for s in snapshot["suppliers"]}
        present = len(expected_ids & vendors)
        unrelated = sum(1 for s in snapshot["suppliers"] if s["vendor_id"] not in expected_ids)
    return {"requests": len(rows), "verified": c["VERIFIED"], "missing": c["MISSING"], "conflict": c["CONFLICT"],
            "unknown": c["UNKNOWN"], "distinct_expected": len(expected_ids), "distinct_present": present,
            "unrelated_rows": unrelated}


# ====================================================================== explanation from receipts
def explain(j: Journal, case_id: str, finding: dict[str, Any]) -> dict[str, Any]:
    """Attach observations by request ID. Never changes status; absence means 'Cause unknown'."""
    g = j.goal_by_request(case_id, finding["request_id"])
    if not g:
        return {"cause_status": "UNKNOWN", "decision_id": None,
                "explanation": {"summary": "Cause unknown: no agent receipt exists for this request.",
                                "route": "manual review"}}
    with j.connect() as c:
        rows = c.execute("SELECT * FROM decisions WHERE case_id=? AND goal_id=? ORDER BY seq", (case_id, g["goal_id"])).fetchall()
    decs = [j._dec(r) for r in rows]
    if not decs:
        return {"cause_status": "UNKNOWN", "decision_id": None,
                "explanation": {"summary": "Cause unknown: the goal exists but no decision was recorded.",
                                "route": "manual review"}}
    original = next((d for d in decs if d["mode"] != "repair"), decs[0])
    current = next((d for d in reversed(decs) if d["status"] != "SUPERSEDED"), decs[-1])
    with j.connect() as c:
        ins = [dict(r) for r in c.execute("SELECT * FROM edges WHERE dst=?", (f"dec:{original['decision_id']}",))]
    alias_edge = next((e for e in ins if e["src"].startswith("fact:alias:")), None)
    consumed = None
    if alias_edge:
        f = j.fact(case_id, alias_edge["src"][5:], alias_edge["src_revision"])
        consumed = {"fact": alias_edge["src"][5:], "revision": alias_edge["src_revision"],
                    "vendor_id": f["value"].get("vendor_id") if f else None}
    out = (original.get("outcome") or {})
    exp_v = finding["expected"]["vendor_id"]
    detail = {"decision_id": original["decision_id"], "disposition": original["disposition"],
              "reason": original["reason"], "worker_vendor": out.get("vendor_id"),
              "supplier_id": out.get("supplier_id"), "consumed_alias": consumed,
              "current_decision_id": current["decision_id"], "current_status": current["status"]}
    if finding["status"] == F.VERIFIED.value:
        detail["summary"] = "Receipt agrees with the destination."
        return {"cause_status": "EXPLAINED", "decision_id": original["decision_id"], "explanation": detail}
    if consumed and consumed["vendor_id"] and consumed["vendor_id"] != exp_v:
        verb = "reused" if original["disposition"] == "REUSE" else "targeted"
        detail["summary"] = (f"Worker read {consumed['fact']}@{consumed['revision']} -> {consumed['vendor_id']} "
                             f"(register expects {exp_v}) and {verb} {out.get('supplier_id') or 'a supplier'} "
                             f"with no write for {exp_v}.")
        detail["mismatch"] = True
        return {"cause_status": "EXPLAINED", "decision_id": original["decision_id"], "explanation": detail}
    detail["summary"] = f"A receipt exists ({original['disposition']} {original['reason']}) but does not explain the gap."
    return {"cause_status": "PARTIAL", "decision_id": original["decision_id"], "explanation": detail}


# ====================================================================== persisted scan
def run_scan(j: Journal, sandbox, case_id: str, batch_id: Optional[str] = None, trigger: str = "on_demand") -> dict[str, Any]:
    ensure_schema(j)
    b, rev = register.batch_of(j, case_id)
    batch_id = batch_id or b
    reqs = register.requests(j, case_id, batch_id)
    if not reqs:
        from contracts import NotFound
        raise NotFound(f"unknown batch {batch_id}")
    t0 = time.time()
    snap = sandbox.read_snapshot(case_id)
    res = compare(reqs, snap)
    scan_id = new_id("scan")
    with j.tx() as c:
        seq = j.next_seq(c, "scan")
        c.execute("INSERT INTO scans VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (scan_id, case_id, batch_id, rev, t0, time.time(), snap.get("revision"), int(res["complete"]),
                   snap.get("error"), canonical(res["counts"]), trigger, seq))
    for f in res["findings"]:
        ex = explain(j, case_id, f) if res["complete"] else {"cause_status": "UNKNOWN", "decision_id": None,
                                                             "explanation": {"summary": "Read incomplete: status unknown. Repair blocked."}}
        repairable = res["complete"] and f["status"] in ("MISSING", "CONFLICT") and ex["cause_status"] == "EXPLAINED"
        with j.tx() as c:
            c.execute("INSERT INTO findings VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (new_id("fnd"), scan_id, case_id, f["request_id"], f["status"], f["reason"],
                       canonical(f["expected"]), canonical(f["observed"]), ex["decision_id"], ex["cause_status"],
                       canonical(ex["explanation"]), int(repairable)))
    with j.tx() as c:
        j.event(c, case_id, "scan", {"scan_id": scan_id, "complete": res["complete"], **res["counts"]})
    return get_scan(j, scan_id)


def _f(r) -> dict[str, Any]:
    return dict(r) | {"expected": loads(r["expected"]), "observed": loads(r["observed"]),
                      "explanation": loads(r["explanation"]), "repairable": bool(r["repairable"])}


def get_scan(j: Journal, scan_id: str) -> dict[str, Any]:
    ensure_schema(j)
    with j.connect() as c:
        s = c.execute("SELECT * FROM scans WHERE scan_id=?", (scan_id,)).fetchone()
        if not s:
            from contracts import NotFound
            raise NotFound("unknown scan")
        fs = c.execute("SELECT * FROM findings WHERE scan_id=? ORDER BY request_id", (scan_id,)).fetchall()
    return dict(s) | {"complete": bool(s["complete"]), "counts": loads(s["counts"]), "findings": [_f(f) for f in fs]}


def latest_scan(j: Journal, case_id: str) -> Optional[dict[str, Any]]:
    ensure_schema(j)
    with j.connect() as c:
        s = c.execute("SELECT scan_id FROM scans WHERE case_id=? ORDER BY seq DESC LIMIT 1", (case_id,)).fetchone()
    return get_scan(j, s[0]) if s else None


def scans(j: Journal, case_id: str) -> list[dict[str, Any]]:
    ensure_schema(j)
    with j.connect() as c:
        rows = c.execute("SELECT * FROM scans WHERE case_id=? ORDER BY seq", (case_id,)).fetchall()
    return [dict(r) | {"complete": bool(r["complete"]), "counts": loads(r["counts"])} for r in rows]


def finding(j: Journal, finding_id: str) -> dict[str, Any]:
    ensure_schema(j)
    with j.connect() as c:
        r = c.execute("SELECT * FROM findings WHERE finding_id=?", (finding_id,)).fetchone()
    if not r:
        from contracts import NotFound
        raise NotFound("unknown finding")
    return _f(r)
