"""Use Relay's existing deterministic order and budget rules for every quote."""
import re

from rules import draft_po_v1, reserve_v1
from .requirements import forbidden_text, guidance, prose_rules, required_text


def _rupees(paise):
    whole, fraction = divmod(paise, 100)
    grouped = re.sub(r"(?<=\d)(?=(?:\d\d)*\d{3}$)", ",", str(whole))
    return f"₹{grouped}.{fraction:02d}"


def proposal(job, required):
    """Generate the same buyer notice for the composer, preview and final dispatch."""
    offer = job["outcome"]["winner"]
    budget = job["inputs"]["budget"]
    days = offer["lead_days"]
    body = "\n".join([
        "Draft purchase request awaiting operator review.",
        *required,
        f"We recommend {offer['name']} ({offer['vendor']}) at {_rupees(offer['amount'])} "
        f"with delivery in {days} {'day' if days == 1 else 'days'}.",
        f"Budget {_rupees(budget)} · {_rupees(budget - offer['amount'])} would remain.",
        "No order placed or funds reserved.",
        "",
        "Is this an approved supplier?",
        "Do we have a valid quote?",
        "Has an independent budget check been completed?",
    ])
    return {"title": "Draft purchase request for review", "body": body}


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


def verify(request, suppliers, winner):
    """Check the actual recommendation independently, without trusting ranking flags."""
    candidates = []
    for q in request.quotes:
        vendor = suppliers.get(q.vendor.casefold())
        if (vendor and vendor["purchasing"] and vendor["name"].casefold() == q.name.casefold()
                and q.amount <= request.budget and q.lead_days <= request.required_days):
            candidates.append(q)
    best = min(candidates, key=lambda q: (q.amount, q.lead_days, q.vendor), default=None)
    if not best or best.model_dump() != winner:
        raise ValueError("Supplier or pricing changed. Recheck quotes before approving.")


def run(settings, request, context, record):
    from . import register
    from .model import generate

    rows = assess(request, register.read())
    record("Scout", f"Compared {len(rows)} quotes against the supplier register.", rows)
    if rows[0]["issues"]:
        record("Ledger", "No offer meets the purchasing conditions. No draft created.")
        return "blocked", {"quotes": rows}
    winner = {k: v for k, v in rows[0].items() if k != "issues"}
    remaining = request.budget - winner["amount"]
    record("Ledger", "Verified authority, budget and delivery date.", {"remaining_paise": remaining})
    required = required_text(context)
    # Render internal references separately so they cannot become conditions on a supplier's quote.
    heading = "Buyer record\n" + "\n".join(required) + "\n\n" if required else ""
    if prose_rules(context):
        heading = "Draft purchase request. Awaiting operator review.\n\n" + heading
    notes = heading + generate(settings, "You are a purchasing analyst. Write a short due diligence checklist "
                       "for the buyer based on this requirement, the policy and the eligible supplier. "
                       "List at most three questions. Do not change the selected vendor, quote amounts "
                       "or claim any approval.", dict(requirement=request.brief, supplier=winner["name"],
                                                    lead_days=winner["lead_days"],
                                                    policies=guidance(context, separate_literals=True),
                                                    forbidden_text=forbidden_text(context)))
    record("Forge", "Prepared a purchase request and a buyer checklist.", winner)
    verify(request, register.read(), winner)
    record("Relay", "Rechecked the selection against the original quotes and current register.")
    return "review", dict(quotes=rows, winner=winner, remaining_paise=remaining, notes=notes)
