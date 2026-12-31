"""Use Relay's existing deterministic order and budget rules for every quote."""
from rules import draft_po_v1, reserve_v1


def assess(request, suppliers):
    rows = []
    for q in request.quotes:
        key = q.vendor.casefold()
        registered = suppliers.get(key)
        issues = []
        if not registered:
            issues.append("Unknown supplier code")
        elif registered["name"].casefold() != q.name.casefold():
            issues.append("Supplier name differs from register")
        approved = bool(registered and registered["purchasing"])
        order = draft_po_v1(dict(supplier=dict(vendor_id=key, supplier_id=key, eligible=True),
                                 approved_vendors=[key] if approved else [], amount_paise=q.amount,
                                 po_id="preview", request_id="preview"))
        if not order["outcome"]["eligible"]:
            issues.append("Purchasing not authorized")
        elif not reserve_v1(dict(order=order["outcome"], available_paise=request.budget,
                                 hold_id="preview"))["outcome"]["eligible"]:
            issues.append("Over budget")
        if q.lead_days > request.required_days:
            issues.append("Late delivery")
        rows.append(q.model_dump() | {"issues": issues})
    return sorted(rows, key=lambda r: (bool(r["issues"]), r["amount"], r["lead_days"], r["vendor"]))
