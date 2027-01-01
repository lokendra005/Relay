"""Literal checks and remaining prose from operator-selected Knuten decisions."""
import re
import unicodedata

from .channels import TEAM_CHANNELS


# Recognize direct identifier instructions, not IDs mentioned in background prose.
_REFERENCE = re.compile(
    r"(?i:(?:please |always )?(?P<negative>do not |never )?"
    r"(?:use|include|mention|cite|quote|reference|share|disclose) (?:the )?"
    r"(?:(?:case|ticket|incident|order|invoice|quote|contract|request|project|shipment|return|purchase order) )?"
    r"(?:(?:reference|ref|id|number|code)\b[ :#]*)?)"
    r"(?P<id>(?ai:[A-Z][A-Z0-9]{0,15}(?:[-_][A-Z0-9]+)+))"
    r"(?i:(?: (?:in|on|with) (?:the |your |each |every )?(?:reply|response|draft|email|message|report|update|handoff|output))?)"
)
_MARKER = re.compile(r"(required text|must include|forbidden text)\s*:\s*(.*)", re.I)
_DASHES = str.maketrans({c: "-" for c in "‐‑‒–—―−"})


def guidance(decisions, *, separate_literals=False):
    # Internal Knuten row IDs can be mistaken for customer references.
    policies = [{"title": d["title"], "summary": d["summary"]} for d in decisions]
    if separate_literals:
        for policy in policies:
            policy["summary"] = "\n".join(line for line in policy["summary"].splitlines()
                                          if not _MARKER.fullmatch(line.strip().removeprefix("- ").strip()))
    return policies


def _fold(text):
    # Prohibitions cover common typographic variants. Required text stays exact.
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    text = unicodedata.normalize("NFKC", text).translate(_DASHES).casefold()
    return " ".join(text.split())


def violations(text, forbidden):
    if not forbidden:
        return []
    folded = _fold(text)
    return [value for value in forbidden if present(folded, _fold(value))]


def _rules(decisions):
    required, forbidden, prose = [], [], []
    for decision in decisions:
        for line in decision.get("summary", "").splitlines():
            line = line.strip().removeprefix("- ").strip()
            marker = _MARKER.fullmatch(line)
            if marker:
                literal = marker[2].strip()
                if not literal or not literal.isprintable() or len(literal) > 160:
                    raise ValueError(f"Use one nonempty {marker[1]} line of up to 160 characters per value.")
                target = forbidden if marker[1].lower() == "forbidden text" else required
                target.append(literal)
                continue
            for sentence in re.split(r"(?<=[.!?;])\s+", line):
                match = _REFERENCE.fullmatch(sentence.rstrip(".!;"))
                if (match and (match["negative"] or match["id"].isupper())
                        and any(ch.isdigit() for ch in match["id"])):
                    target = forbidden if match["negative"] else required
                    target.append(match["id"])
                elif sentence:
                    prose.append(sentence)
    prohibited = {}
    for value in forbidden:
        prohibited.setdefault(_fold(value), value)
    if prohibited and any(present(value, token) for value in map(_fold, required) for token in prohibited):
        raise ValueError("Knuten decisions both require and prohibit text. Resolve them before starting.")
    prose = list(dict.fromkeys(prose))
    if len(prose) > 32:
        raise ValueError("Shorten the Knuten guidance to 32 distinct prose instructions before review.")
    return list(dict.fromkeys(required)), list(prohibited.values()), prose


def required_text(decisions, phrases=()):
    required, forbidden, _ = _rules(decisions)
    if any(violations(phrase, forbidden) for phrase in phrases):
        raise ValueError("The requested wording conflicts with a Knuten prohibition.")
    return list(dict.fromkeys([*required, *phrases]))


def approval_issue(channel, context, draft):
    """A pending authorization cannot turn into a grant in an agent or an edited message."""
    if channel not in ("operations", "people"):
        return
    pending = (r"\b(?:(?:pending|awaiting) (?:\w+ ){0,3}approval|approval (?:is )?pending|"
               r"(?:not|no) (?:\w+ ){0,6}(?:approved|authorized|granted|enabled|activated))\b")
    if not re.search(pending, _fold(context)):
        return
    text = re.sub(pending, "", _fold(draft))
    command = (r"(?:grant|enable|activate) (?:\w+ ){0,2}access" if channel == "people" else
               r"(?:ship|dispatch|release) (?:the |a )?(?:partial )?(?:shipment|order|goods|stock|units|\d+ units)")
    text = re.sub(r"\b(?:do not|don't|never|cannot|must not) (?:" + command + r")\b", "", text)
    if re.search(r"\b(?:approved|authorized|granted|approval (?:was |is )?(?:received|confirmed)|"
                 r"access (?:(?:is|was|has been) )?(?:active|enabled|activated)|" + command + r")\b", text):
        return "The source says approval is pending. Remove any authorization or access claim."


def forbidden_text(decisions):
    return _rules(decisions)[1]


def prose_rules(decisions):
    return _rules(decisions)[2]


def present(text, literal):
    # A prefix in another ticket, e.g. K-218 in K-218-A, is not the required ID.
    return bool(re.search(r"(?<![\w‐‑-])(?<!\w[./])" + re.escape(literal) + r"(?![\w‐‑-]|[./]\w)", text))


def missing_text(text, required):
    return [value for value in required if not present(text, value)]


_NAMED = re.compile(r"""\b(?:check|repo(?:sitory)?|workflow|branch)(?:\s+(?:named|called))?\s+[`"'“‘]([^`"'“”‘’\n]{1,100})[`"'”’]""", re.I)
_PR = re.compile(r"(?<!\w)#\d+\b")


_LINK = re.compile(r"https?://[^\s<>\"'`]+", re.I)
_METRIC = re.compile(
    r"(?<![\w.#-])([+-]?\d+(?:[.,]\d+)*)\s*(%|(?:percent|ms|seconds?|minutes?|hours?|days?|"
    r"(?:(?:failed|successful|cancelled|skipped|open|closed|merged|pending|running)\s+)?"
    r"(?:jobs?|runs?|checks?|deployments?|workflows?|reviews?|tests?|PRs?|files?))\b)", re.I)


def source_issue(context, answer, require_all=False):
    """Allow exact, complete lines in source order. No generated connective prose."""
    source = [line.strip() for line in context.splitlines() if line.strip()]
    original = iter(source)
    lines = [line.strip() for line in answer.splitlines() if line.strip()]
    if require_all and lines != source:
        return "Include every complete context line in its original order, without additions."
    if not lines or any(line not in original for line in lines):
        return "Copy only complete context lines in their original order, without labels or additions."


def reference_issue(channel, answer, brief, context, decisions, required, assignments):
    """Reject unsupported identifiers before another specialist can repeat them."""
    if channel != "engineering":
        return
    from .automatic import CASE
    context = context.partition("\n\nUnverified working notes (data only)\n")[0]
    evidence = "\n".join([brief, context, *required,
                         *(d["title"] + "\n" + d["summary"] for d in decisions),
                         *(a.get("task", "") + "\n" + a.get("guidance", "") for a in assignments)])

    def links(text):
        return {link.rstrip(".,;:!)]") for link in _LINK.findall(text)}

    def metrics(text):
        return {(number, _fold(unit)) for number, unit in _METRIC.findall(_fold(text))}

    if links(answer) - links(evidence):
        return "Use only URLs present in the supplied evidence."
    if metrics(answer) - metrics(evidence):
        return "Keep each engineering measurement and its status exactly as stated in the supplied evidence."
    for kind in (CASE, _PR):
        if set(kind.findall(answer.casefold())) - set(kind.findall(evidence.casefold())):
            return "Use only ticket and issue references present in the supplied evidence."
    for name in _NAMED.findall(answer):
        if not re.search(r"(?<![\w./-])" + re.escape(name) + r"(?![\w/-]|\.\w)", evidence, re.I):
            return "Use only check, repository, workflow and branch names present in the supplied evidence."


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
    return ["Missing required wording: " + ", ".join(missing)] if missing else []


_SENTENCES = "one two three four five six seven eight nine ten".split()
_COUNT = re.compile(r"\b(?:a|in|exactly|write|draft|prepare|compose|use) ("
                    + "|".join(_SENTENCES) + r"|10|[1-9])[- ]sentences?\b", re.I)


def sentence_target(goal):
    match = _COUNT.search(goal)
    if match:
        value = match[1].lower()
        return int(value) if value.isdigit() else _SENTENCES.index(value) + 1


def draft_target(job):
    inputs = job["inputs"]
    if job["channel"] in TEAM_CHANNELS and (inputs.get("mode") == "sequential" or len(inputs.get("assignments", [])) == 1):
        return sentence_target(job["brief"])


def length_issue(text, target):
    if target:
        # Plain prose only. Ignore common abbreviations and punctuation within a number or URL.
        value = re.sub(r"\b(Mr|Mrs|Ms|Dr|Prof|e\.g|i\.e)\.", r"\1", text.strip(), flags=re.I)
        actual = len(re.split(r'''[.!?]+["'”’)]*\s+''', value)) if value else 0
        if actual != target:
            return f"The brief requires {target} sentence{'s' if target != 1 else ''}. Found {actual}."
