"""Literal checks for operator-selected Knuten decisions. Prose still needs review."""
import re


# Recognize direct identifier instructions, not IDs mentioned in background prose.
_REFERENCE = re.compile(
    r"(?i:(?:please |always )?(?P<negative>do not |never )?"
    r"(?:use|include|mention|cite|quote|reference|share|disclose) (?:the )?"
    r"(?:(?:case|ticket|incident|order|invoice|quote|contract|request|project|shipment|return|purchase order) )?"
    r"(?:(?:reference|ref|id|number|code)\b[ :#]*)?)"
    r"(?P<id>[A-Z][A-Z0-9]{0,15}(?:[-_][A-Z0-9]+)+)"
    r"(?i:(?: (?:in|on|with) (?:the |your |each |every )?(?:reply|response|draft|email|message|report|update|handoff|output))?)"
)
_MARKER = re.compile(r"(?:required text|must include)\s*:\s*(.*)", re.I)


def guidance(decisions, *, separate_literals=False):
    # Internal Knuten row IDs can be mistaken for customer references.
    policies = [{"title": d["title"], "summary": d["summary"]} for d in decisions]
    if separate_literals:
        for policy in policies:
            policy["summary"] = "\n".join(line for line in policy["summary"].splitlines()
                                          if not _MARKER.fullmatch(line.strip().removeprefix("- ").strip()))
    return policies


def required_text(decisions):
    required, forbidden = [], set()
    for decision in decisions:
        for line in decision.get("summary", "").splitlines():
            line = line.strip().removeprefix("- ").strip()
            marker = _MARKER.fullmatch(line)
            if marker:
                literal = marker[1].strip()
                if not literal or not literal.isprintable() or len(literal) > 160:
                    raise ValueError("Use one nonempty Required text line of up to 160 characters per value.")
                required.append(literal)
                continue
            for sentence in re.split(r"(?<=[.!?;])\s+", line):
                match = _REFERENCE.fullmatch(sentence.rstrip(".!;"))
                if match and any(ch.isdigit() for ch in match["id"]):
                    if match["negative"]:
                        forbidden.add(match["id"])
                    else:
                        required.append(match["id"])
    if any(present(value, token) for value in required for token in forbidden):
        raise ValueError("Knuten decisions both require and prohibit a reference. Resolve them before starting.")
    return list(dict.fromkeys(required))


def present(text, literal):
    # A prefix in another ticket, e.g. K-218 in K-218-A, is not the required ID.
    return bool(re.search(r"(?<![\w‐‑-])(?<!\w[./])" + re.escape(literal) + r"(?![\w‐‑-]|[./]\w)", text))


def missing_text(text, required):
    return [value for value in required if not present(text, value)]


def check_outputs(channel, outcome, required):
    if not required:
        return []
    if channel == "sales":
        texts = [d["draft"] for d in outcome.get("drafts", [])]
    elif channel == "procurement":
        texts = [outcome.get("notes", "")]
    else:
        texts = [a["answer"] for a in outcome.get("agents", [])] + [outcome.get("summary", "")]
    missing = [v for v in required if not texts or any(not present(text, v) for text in texts)]
    return ["Missing required Knuten text: " + ", ".join(missing)] if missing else []
