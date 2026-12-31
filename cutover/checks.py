"""Independent open-payables check. Never use the importer's mapping to infer approval."""
import csv
import hashlib
import io
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal

from contracts import FindingStatus as Status, Invalid

LEDGER = ("invoice_id", "supplier_id", "outstanding", "currency", "due_date")
MAP = ("legacy_supplier", "erp_supplier")
CURRENCIES = "INR USD GBP EUR AED SGD CAD AUD".split()
LIMIT = 10000
MAX_BYTES = 4 * 1024 * 1024


def read_header(name, reader):
    fields = next(reader, [])
    if not 1 <= len(fields) <= 150 or any(len(c) > 120 or "\r" in c or "\n" in c for c in fields):
        raise Invalid(f"{name}, line 1 — Use one header line with up to 150 columns of 120 characters each.")
    header = [c.strip() for c in fields]
    if "" in header or len(set(header)) != len(header):
        raise Invalid(f"{name}, line 1 — Use a header with distinct, non-empty column names.")
    return header


def parse(name, text, fields, columns):
    def fail(message):
        raise Invalid(f"{name}, line {reader.line_num or 1} — {message}")

    raw = text.encode("utf-8")
    if len(raw) > MAX_BYTES:
        raise Invalid(f"{name} exceeds the 4 MiB file limit.")
    reader = csv.reader(io.StringIO(text.removeprefix("\ufeff"), newline=""), strict=True)
    rows = []
    try:
        header = read_header(name, reader)
        selected = [columns.get(k, k) for k in fields]
        if len(set(selected)) != len(fields) or not set(selected) <= set(header):
            fail(f"Choose a different column for each of {', '.join(fields)}.")
        positions = [header.index(k) for k in selected]
        for cells in reader:
            if not cells:
                continue
            if len(rows) >= LIMIT:
                fail(f"Limit is {LIMIT:,} records per export.")
            if len(cells) != len(header):
                fail("Column count differs from the header. Check commas and quoting.")
            row = dict(zip(fields, (cells[i].strip() for i in positions)))
            for key, value in row.items():
                if not value or len(value) > 120 or not value.isprintable():
                    fail(f"Use 1–120 printable characters in {key}.")
            if fields == LEDGER:
                value = row["outstanding"]
                if not re.fullmatch(r"[0-9]{1,14}(\.[0-9]{1,2})?", value) or Decimal(value) <= 0:
                    fail("Expected a positive outstanding amount like 1234.50, without grouping.")
                row["outstanding"] = f"{Decimal(value):.2f}"
                if row["currency"] not in CURRENCIES:
                    fail(f"Supported currencies are {', '.join(CURRENCIES)}.")
                try:
                    if date.fromisoformat(row["due_date"]).isoformat() != row["due_date"]:
                        raise ValueError
                except ValueError:
                    fail("Expected a valid due date in YYYY-MM-DD format.")
            rows.append(dict(row, line=reader.line_num))
    except csv.Error as exc:
        fail(str(exc))
    if not rows:
        fail("No data rows. Check the export filters.")
    return dict(name=name, sha256=hashlib.sha256(raw).hexdigest(),
                columns=dict(zip(fields, selected)), rows=rows)


def group(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[row[key]].append(row)
    return groups


def totals(rows, mapping=None):
    result = defaultdict(Decimal)
    for row in rows:
        supplier = row["supplier_id"]
        if mapping is not None:
            choices = mapping[supplier]
            if len(choices) != 1:
                return None
            supplier = choices[0]["erp_supplier"]
        result[supplier, row["currency"]] += Decimal(row["outstanding"])
    return result


def compare(source, approved, target, previous=None):
    before = group(source["rows"], "invoice_id")
    after = group(target["rows"], "invoice_id")
    mapping = group(approved["rows"], "legacy_supplier")
    expected, actual = totals(source["rows"], mapping), totals(target["rows"])
    balances = [] if expected is None else [
        dict(supplier=k[0], currency=k[1], expected=f"{expected[k]:.2f}", actual=f"{actual[k]:.2f}")
        for k in sorted(expected.keys() | actual.keys())]
    prior = {r["id"]: r for r in previous["items"]} if previous else {}
    items, routes = [], defaultdict(list)
    for key in sorted(before.keys() | after.keys() | prior.keys()):
        left, right = before[key], after[key]
        choices = mapping[left[0]["supplier_id"]] if len(left) == 1 else []
        supplier = choices[0]["erp_supplier"] if len(choices) == 1 else None
        reasons = []
        if len(left) > 1:
            reasons.append("Duplicate source ID")
        if len(right) > 1:
            reasons.append("Duplicate ERP ID")
        if not left and right:
            reasons.append("ERP only")
        if left and not right:
            reasons.append("Missing in ERP")
        if len(left) == 1 and not supplier:
            reasons.append("Ambiguous mapping" if choices else "No approved mapping")
        if len(left) == len(right) == 1:
            a, b = left[0], right[0]
            if supplier and supplier != b["supplier_id"]:
                reasons.append("Wrong supplier")
            for field, label in zip(LEDGER[2:], ("Amount", "Currency", "Due date")):
                if a[field] != b[field]:
                    reasons.append(label)
            if reasons == ["Wrong supplier"]:
                routes[supplier, b["supplier_id"], a["outstanding"], a["currency"]].append(key)
        if not left and not right:
            status = "REMOVED"
        elif not reasons:
            status = Status.VERIFIED
        elif left and not right:
            status = Status.MISSING
        elif left and not supplier:
            status = Status.UNKNOWN
        else:
            status = Status.CONFLICT
        old = prior.get(key)
        change = ""
        changes = []
        if previous:
            prior_rows = old["target"] if old else []
            if len(prior_rows) == len(right) == 1:
                for key_name in LEDGER[1:]:
                    was, current = prior_rows[0][key_name], right[0][key_name]
                    if was != current:
                        changes.append(f"{key_name.replace('_', ' ')} {was} → {current}")
            elif len(prior_rows) != len(right):
                changes.append(f"ERP row count {len(prior_rows)} → {len(right)}")
            if reasons:
                change = "Still open" if old and old["reasons"] else "New issue"
            elif old and old["reasons"]:
                change = "Resolved"
        if status != "REMOVED" or change:
            items.append(dict(id=key, source=left, target=right, mapping=choices[:2],
                              expected=supplier, reasons=reasons, status=status, change=change, changes=changes))
    for item in items:
        if item["reasons"] == ["Wrong supplier"]:
            row = item["target"][0]
            a, b = item["expected"], row["supplier_id"]
            value, currency = row["outstanding"], row["currency"]
            opposite = routes[b, a, value, currency]
            if len(routes[a, b, value, currency]) == len(opposite) == 1:
                item["pair"] = opposite[0]
    files = [{k: v for k, v in f.items() if k != "rows"} | {"count": len(f["rows"])}
             for f in (source, approved, target)]
    return dict(files=files, items=items, balances=balances,
                previous_export=previous["files"][2] if previous else None,
                issues=sum(bool(i["reasons"]) for i in items))
