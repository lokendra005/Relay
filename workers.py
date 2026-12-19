"""Three role workers (sourcing, purchasing, finance). Scripted mode is deterministic.

Workers never write: they read through handles and submit proposals to the dispatcher.
Later inputs are computed only from returned handles. A missing proof stops the worker
with a receipt instead of a guess.
"""
from __future__ import annotations

import os
from typing import Any, Callable, Optional

from contracts import Denied, Disposition, Invalid, Mode, Role, TaskInput, canonical
from journal import loads
from tools import Relay


def _sourcing(relay: Relay, run_id: str, t: TaskInput) -> dict[str, Any]:
    try:
        h = relay.read_fact(run_id, f"alias:{t.alias}")
    except Invalid:
        return relay.record_stop(run_id, "UNKNOWN_ALIAS", verb="ensure_supplier")
    return relay.propose(run_id, "ensure_supplier", {"terms": t.terms}, [h["handle"]],
                         reason_code="ENSURE_FROM_APPROVED_MAPPING")


def _parent(relay: Relay, run_id: str, request_id: Optional[str], verb: str):
    try:
        return relay.read_decision(run_id, request_id or ""), None
    except Denied as e:
        return None, relay.record_stop(run_id, e.code, Disposition.DENY, verb=verb)


def _draft(relay: Relay, run_id: str, t: TaskInput) -> dict[str, Any]:
    sup, stop = _parent(relay, run_id, t.supplier_request, "draft_po")
    if stop:
        return stop
    pol = relay.read_fact(run_id, f"policy:{t.policy}")
    handles = [pol["handle"]] + ([sup["handle"]] if sup else [])
    return relay.propose(run_id, "draft_po", {"po_id": t.po_id, "amount_paise": t.amount_paise}, handles,
                         reason_code="DRAFT_FROM_SUPPLIER_DECISION")


def _reserve(relay: Relay, run_id: str, t: TaskInput) -> dict[str, Any]:
    order, stop = _parent(relay, run_id, t.order_request, "reserve")
    if stop:
        return stop
    budget = relay.read_budget(run_id)
    handles = [budget["handle"]] + ([order["handle"]] if order else [])
    return relay.propose(run_id, "reserve", {"hold_id": t.hold_id}, handles, reason_code="RESERVE_FOR_DRAFT")


def _notice(relay: Relay, run_id: str, t: TaskInput) -> dict[str, Any]:
    order, stop = _parent(relay, run_id, t.order_request, "simulate_notice")
    if stop:
        return stop
    handles = [order["handle"]] if order else []
    return relay.propose(run_id, "simulate_notice", {"notice_id": t.notice_id}, handles,
                         reason_code="NOTIFY_SIMULATED_INTERNAL")


HANDLERS: dict[str, Callable[[Relay, str, TaskInput], dict[str, Any]]] = {
    "ensure_supplier": _sourcing, "draft_po": _draft, "reserve": _reserve, "notice": _notice,
}


def parent_run_for(relay: Relay, case_id: str, t: TaskInput) -> Optional[str]:
    """Delegation: the run that produced the decision this task consumes."""
    ref = t.supplier_request or t.order_request
    if not ref:
        return None
    g = relay.journal.goal_by_request(case_id, ref)
    if not g:
        return None
    with relay.journal.connect() as c:
        r = c.execute("SELECT run_id FROM decisions WHERE goal_id=? ORDER BY seq DESC LIMIT 1", (g["goal_id"],)).fetchone()
    return r[0] if r else None


def run_task(relay: Relay, case_id: str, t: TaskInput, mode: Mode = Mode.SCRIPTED,
             model_worker: Optional[Callable] = None) -> dict[str, Any]:
    ids = relay.start_run(case_id, t, mode=mode, parent_run=parent_run_for(relay, case_id, t),
                          model=os.environ.get("RELAY_MODEL") if mode == Mode.MODEL else None,
                          prompt_version="model.v1" if mode == Mode.MODEL else "scripted.v1")
    try:
        if mode == Mode.MODEL and model_worker is not None:
            receipt = model_worker(relay, ids["run_id"], t)
        else:
            receipt = HANDLERS[t.task](relay, ids["run_id"], t)
        relay.finish_run(ids["run_id"], "DONE")
        return receipt
    except Exception:
        relay.finish_run(ids["run_id"], "ERROR")
        raise


def run_scenario(relay: Relay, case_id: str, request_key: str, mode: Mode = Mode.SCRIPTED,
                 skip: Optional[set[str]] = None) -> dict[str, Any]:
    """Run every input task through the three role workers, reconcile, then scan once.

    A repeated request key with the same payload returns the same run; a different payload conflicts.
    `skip` (tests only) suppresses tasks to simulate a worker that silently never touched a request.
    """
    from contracts import Conflict, RelayError
    import scan as scanner
    j = relay.journal
    payload = {"mode": mode.value, "skip": sorted(skip or [])}
    with j.connect() as c:
        prior = c.execute("SELECT result FROM run_requests WHERE case_id=? AND request_key=?",
                          (case_id, request_key)).fetchone()
        already = c.execute("SELECT COUNT(*) FROM run_requests WHERE case_id=?", (case_id,)).fetchone()[0]
    if prior:
        res = loads(prior[0])
        if res["payload"] != payload:
            raise Conflict("request key reused with a different payload", code="KEY_CONFLICT")
        return res | {"repeated": True}
    if already:
        raise Conflict("this case already ran; create a fresh case to run again", code="ALREADY_RAN")
    model_worker = None
    if mode == Mode.MODEL:
        from model_agent import model_sourcing_worker, model_available
        ok, why = model_available()
        if not ok:
            raise RelayError(f"live model mode unavailable: {why}", code="MODEL_UNAVAILABLE")
        model_worker = model_sourcing_worker
    receipts = []
    stopped = set()
    for t in relay.tasks(case_id):
        deps = {t.supplier_request, t.order_request} - {None}
        if (skip and t.request_id in skip) or deps & stopped:
            stopped.add(t.request_id)
            continue
        use_model = mode == Mode.MODEL and t.role == Role.SOURCING and t.alias == "Services"
        r = run_task(relay, case_id, t, Mode.MODEL if use_model else Mode.SCRIPTED,
                     model_worker if use_model else None)
        if use_model and r["disposition"] not in ("EXECUTE", "REUSE"):
            stopped.add(t.request_id)          # stop dependent work; the scan still runs
        receipts.append({"decision_id": r["decision_id"], "request_id": t.request_id,
                         "disposition": r["disposition"], "reason": r["reason"]})
    reconciled = relay.reconcile(case_id)
    sc = scanner.run_scan(j, relay.sandbox, case_id, trigger="run")
    run_id = f"batchrun_{abs(hash((case_id, request_key))) % 10**10:010d}"
    result = {"run_id": run_id, "scan_id": sc["scan_id"], "case_id": case_id, "request_key": request_key,
              "mode": mode.value, "payload": payload, "decisions": receipts, "reconciled": reconciled,
              "skipped": sorted(stopped)}
    with j.tx() as c:
        c.execute("INSERT INTO run_requests VALUES (?,?,?)", (case_id, request_key, canonical(result)))
    return result
