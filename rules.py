"""Pure, versioned business rules. Same inputs -> same result. No I/O.

The dispatcher calls these at run time; the repair engine calls the *recorded* version
again over a read-only overlay where only the corrected fact and recomputed parents differ.
"""
from __future__ import annotations

from typing import Any, Callable, Optional

from contracts import Disposition as D

Result = dict[str, Any]


def _r(disposition: D, reason: str, outcome: dict[str, Any], op: Optional[dict[str, Any]] = None) -> Result:
    return {"disposition": disposition.value, "reason": reason, "outcome": outcome, "op": op}


def ensure_supplier_v1(i: dict[str, Any]) -> Result:
    vendor, terms, existing = i.get("vendor_id"), i.get("terms"), i.get("existing")
    if not vendor or not terms:
        return _r(D.REVIEW, "MISSING_INPUT", {"vendor_id": vendor, "eligible": False, "effect": "none"})
    if existing:
        if existing.get("terms") == terms:
            return _r(D.REUSE, "SAME_VENDOR_SAME_TERMS",
                      {"vendor_id": vendor, "supplier_id": existing.get("supplier_id"), "eligible": True,
                       "effect": "reuse"})
        return _r(D.DENY, "TERMS_CONFLICT", {"vendor_id": vendor, "eligible": False, "effect": "none"})
    return _r(D.EXECUTE, "NEW_SUPPLIER", {"vendor_id": vendor, "supplier_id": None, "eligible": True,
                                           "effect": "create_supplier"},
              {"op": "create_supplier", "key": f"supplier:{vendor}", "payload": {"vendor_id": vendor, "terms": terms}})


def draft_po_v1(i: dict[str, Any]) -> Result:
    sup = i.get("supplier")
    amount, po_id, req = i.get("amount_paise"), i.get("po_id"), i.get("request_id")
    if not sup or not sup.get("eligible"):
        return _r(D.WAIT, "NO_ELIGIBLE_SUPPLIER", {"po_id": po_id, "eligible": False, "effect": "none"})
    vendor = sup.get("vendor_id")
    base = {"po_id": po_id, "vendor_id": vendor, "amount_paise": amount}
    if vendor not in (i.get("approved_vendors") or []):
        return _r(D.DENY, "VENDOR_NOT_APPROVED", base | {"eligible": False, "effect": "none"})
    if not sup.get("supplier_id"):
        return _r(D.WAIT, "SUPPLIER_NOT_REGISTERED", base | {"eligible": False, "effect": "none"})
    return _r(D.EXECUTE, "DRAFT_WITHIN_POLICY", base | {"eligible": True, "status": "DRAFT", "effect": "create_order"},
              {"op": "create_order", "key": f"order:{req}",
               "payload": {"po_id": po_id, "vendor_id": vendor, "supplier_id": sup["supplier_id"], "amount_paise": amount}})


def reserve_v1(i: dict[str, Any]) -> Result:
    order, avail, hold_id = i.get("order"), i.get("available_paise"), i.get("hold_id")
    if not order or not order.get("eligible"):
        return _r(D.DENY, "NO_ELIGIBLE_DRAFT", {"hold_id": hold_id, "eligible": False, "effect": "none"})
    amount = order.get("amount_paise")
    base = {"hold_id": hold_id, "po_id": order.get("po_id"), "amount_paise": amount}
    if avail is None or amount > avail:
        return _r(D.DENY, "INSUFFICIENT_FUNDS", base | {"eligible": False, "effect": "none"})
    return _r(D.EXECUTE, "FUNDS_AVAILABLE", base | {"eligible": True, "status": "ACTIVE", "effect": "create_hold"},
              {"op": "create_hold", "key": f"hold:{order.get('po_id')}:reservation",
               "payload": {"hold_id": hold_id, "po_id": order.get("po_id"), "amount_paise": amount,
                           "purpose": "reservation"}})


def simulate_notice_v1(i: dict[str, Any]) -> Result:
    order, nid = i.get("order"), i.get("notice_id")
    if not order or not order.get("eligible"):
        return _r(D.DENY, "NO_ELIGIBLE_DRAFT", {"notice_id": nid, "eligible": False, "effect": "none"})
    return _r(D.EXECUTE, "NOTIFY_DRAFT", {"notice_id": nid, "ref_po": order.get("po_id"), "eligible": True,
                                          "status": "SENT", "effect": "send_notice"},
              {"op": "send_notice", "key": f"notice:{nid}", "payload": {"notice_id": nid, "ref_po": order.get("po_id")}})


RULES: dict[str, Callable[[dict[str, Any]], Result]] = {
    "ensure_supplier.v1": ensure_supplier_v1,
    "draft_po.v1": draft_po_v1,
    "reserve.v1": reserve_v1,
    "simulate_notice.v1": simulate_notice_v1,
}

# Fields compared between the recorded and recomputed result.
COMPARED = ("disposition", "vendor_id", "eligible", "amount_paise", "effect", "reason")


def normalized(result: Result) -> dict[str, Any]:
    o = result.get("outcome") or {}
    return {"disposition": result.get("disposition"), "vendor_id": o.get("vendor_id"), "eligible": o.get("eligible"),
            "amount_paise": o.get("amount_paise"), "effect": o.get("effect"), "reason": result.get("reason")}
