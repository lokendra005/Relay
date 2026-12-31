"""Exact single-column arithmetic over the operator's supplied CSV."""
import csv
import io
import re
from decimal import Decimal

from .channels import TEAM_CHANNELS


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


_CURRENCY = re.compile(r"[$€£₹¥]|(?<![a-z])(?:INR|GBP|USD|EUR|JPY|CNY|CAD|AUD|NZD|CHF|AED|SGD|HKD|Rs\.?)(?![a-z])", re.I)
_CODES = {"$": "USD", "€": "EUR", "£": "GBP", "₹": "INR", "RS": "INR", "RS.": "INR", "¥": "JPY"}
# Permit plain decimals and standard Western or Indian thousands grouping.
_AMOUNT = (r"[+-]?[ \t]*(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,2}(?:,[0-9]{2})+,[0-9]{3}|[0-9]+)"
           r"(?:\.[0-9]+)?(?![\w%]|[.,][0-9]|[ \t]*%)")
_LABEL = re.compile(r"\b(?:total|sum|amount due|balance due)\b(?:[ \t]+(?:amount|due|is|was|of|equals|comes to|in)\b)*"
                    r"[ \t]*[:=]?[ \t]*", re.I)
_EXPRESSION = re.compile(rf"({_AMOUNT})(?:[ \t]*([+-])[ \t]*({_AMOUNT})[ \t]*=[ \t]*({_AMOUNT}))?")


def _currencies(text):
    return {_CODES.get(code, code) for code in _CURRENCY.findall(text.upper())}


def _decimal(value):
    return Decimal(value.replace(",", "").replace(" ", "").replace("\t", ""))


def _claims(text):
    """Read explicit totals, never unrelated IDs, subtotals, or old amounts."""
    text = _CURRENCY.sub(" ", text.replace("−", "-").replace("**", "")).strip()
    if match := re.fullmatch(rf"({_AMOUNT})\.?", text):
        yield _decimal(match[1])
        return
    for label in _LABEL.finditer(text):
        match = _EXPRESSION.match(text, label.end())
        if not match:
            if re.match(r"[+\-0-9]", text[label.end():]):
                yield None
            continue
        value = _decimal(match[1])
        if match[2]:
            operand = _decimal(match[3])
            value = value + operand if match[2] == "+" else value - operand
            if value != _decimal(match[4]):
                yield None
                continue
        if re.match(r"[ \t]*(?:[=+*/]|-\s*\d|(?:million|billion|lakh|crore)\b)", text[match.end():], re.I):
            yield None
        else:
            yield value


def check_summary(summary, calculation, source, *, title=""):
    """The body must state the result. No title or other total may contradict it."""
    issues = []
    if _currencies(summary + "\n" + title) - _currencies(source):
        issues.append("The draft adds a currency absent from the source. Specify the currency or revise the handoff.")
    expected = Decimal(calculation["sum"])
    claims = list(_claims(summary))
    if not claims:
        issues.append("The draft omits the calculated total. State it as Total followed by the exact amount.")
    if any(value != expected for value in claims + list(_claims(title))):
        issues.append("The stated total disagrees with the CSV or uses an unclear format. Check the original entries.")
    return issues


def release_issues(job, body=None, title=""):
    """Recompute the original CSV and check stored and outgoing drafts without calling a provider."""
    if job["channel"] not in TEAM_CHANNELS:
        return []
    inputs, outcome = job["inputs"], job["outcome"]
    column = inputs.get("total_column")
    if not column and not outcome.get("calculation"):
        return []
    try:
        calculation = totals(inputs["context"], column)
    except (KeyError, TypeError, ValueError):
        return ["The original CSV cannot be verified. Start a new run."]
    if calculation != outcome.get("calculation"):
        return ["The stored calculation no longer matches the CSV. Start a new run."]
    source = inputs.get("brief", job.get("brief", "")) + "\n" + inputs["context"]
    agents = outcome.get("agents", [])
    if not agents or len(agents) != len(inputs.get("assignments", agents)):
        return ["A specialist draft is missing. Start a new run."]
    for agent in agents:
        issues = check_summary(agent.get("answer", ""), calculation, source)
        if issues:
            return issues
    issues = check_summary(outcome.get("summary", ""), calculation, source)
    if not issues and body is not None:
        issues = check_summary(body, calculation, source, title=title)
    return issues
