"""Exact single-column arithmetic over the operator's supplied CSV."""
import csv
import io
import re
from decimal import Decimal


def totals(source: str, column: str):
    try:
        rows = csv.reader(io.StringIO(source, newline=""), strict=True)
        header = [c.strip() for c in next(rows, [])]
        if header.count(column) != 1:
            raise ValueError("Use the exact name of one unique CSV column.")
        index = header.index(column)
        values = []
        for line, row in enumerate(rows, 2):
            if not row:
                continue
            if len(row) != len(header) or not re.fullmatch(r"-?[0-9]{1,15}(?:\.[0-9]{1,6})?", row[index].strip()):
                raise ValueError(f"Check row {line}. Every amount must be a plain decimal.")
            values.append(Decimal(row[index].strip()))
    except csv.Error as exc:
        raise ValueError("Malformed CSV. Check quoting and column boundaries.") from exc
    if not values:
        raise ValueError("Add at least one data row.")
    return {"column": column, "rows": len(values), "sum": str(sum(values)),
            "minimum": str(min(values)), "maximum": str(max(values))}


def check_summary(summary, calculation, source):
    """Flag unsupported currency and omitted totals. Other narrative still needs review."""
    codes = r"(?:[$€£₹]|\b(?:INR|GBP|USD|EUR)\b)"
    used = set(re.findall(codes, summary.upper()))
    allowed = set(re.findall(codes, source.upper()))
    for symbol, code in zip("$€£₹", ("USD", "EUR", "GBP", "INR")):
        if code in allowed or symbol in allowed:
            allowed.update((code, symbol))
    issues = []
    if used - allowed:
        issues.append("The draft adds a currency absent from the source. Specify the currency or revise the handoff.")
    numbers = re.findall(r"-?\d+(?:\.\d+)?", summary.replace(",", ""))
    if Decimal(calculation["sum"]) not in map(Decimal, numbers):
        issues.append("The draft omits the calculated total. Check the original entries.")
    return issues
