"""Optional live tool-calling worker for the Services sourcing task (opt-in, after offline gates pass).

Allowed tools: read_mapping, propose_ensure. One tool per turn, at most four model turns and one
proposed write. Evidence handles are bound on the server; the model never supplies a vendor ID.
Any refusal, fabricated success, invalid input or repeated proposal stops safely with a receipt.
No auto-fallback inside the same run.
"""
from __future__ import annotations

import os
from typing import Any, Optional

from contracts import Disposition, Invalid, TaskInput
from tools import Relay

MAX_TURNS = 4
TOOLS = [
    {"name": "read_mapping", "description": "Read the approved vendor mapping for a supplier alias. Returns an evidence handle.",
     "input_schema": {"type": "object", "properties": {"alias": {"type": "string"}}, "required": ["alias"]}},
    {"name": "propose_ensure", "description": "Propose ensuring a supplier record exists, citing an evidence handle.",
     "input_schema": {"type": "object", "properties": {"evidence": {"type": "string"}, "terms": {"type": "string"}},
                      "required": ["evidence", "terms"]}},
]


def model_available() -> tuple[bool, str]:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return False, "ANTHROPIC_API_KEY is not set"
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False, "the anthropic package is not installed (pip install anthropic)"
    return True, "ok"


def _client():
    import anthropic
    return anthropic.Anthropic()


def model_sourcing_worker(relay: Relay, run_id: str, t: TaskInput, client: Optional[Any] = None) -> dict[str, Any]:
    client = client or _client()
    model = os.environ.get("RELAY_MODEL", "claude-sonnet-5-5")
    system = ("You are the sourcing worker. Use tools only. Read the mapping for your alias, then propose ensuring "
              "the supplier with the requested terms, citing the evidence handle you received. Do not invent IDs.")
    messages: list[dict[str, Any]] = [{"role": "user", "content": f"Task: ensure a supplier for alias '{t.alias}' "
                                                                  f"with terms '{t.terms}'."}]
    proposals = 0
    seen_handles: set[str] = set()
    for _turn in range(MAX_TURNS):
        resp = client.messages.create(model=model, max_tokens=512, system=system, tools=TOOLS, messages=messages)
        content = [b if isinstance(b, dict) else b.model_dump() for b in resp.content]
        messages.append({"role": "assistant", "content": content})   # preserve assistant tool blocks
        uses = [b for b in content if b.get("type") == "tool_use"]
        if not uses:
            text = " ".join(b.get("text", "") for b in content if b.get("type") == "text")
            return relay.record_no_proposal(run_id, claim=text)   # a "done" claim is not an effect
        if len(uses) > 1:
            return relay.record_stop(run_id, "MULTIPLE_TOOL_CALLS", verb="ensure_supplier")
        u = uses[0]
        name, args, tid = u["name"], u.get("input") or {}, u["id"]
        if name == "read_mapping":
            if args.get("alias") != t.alias:
                return relay.record_stop(run_id, "EVIDENCE_SCOPE_MISMATCH", verb="ensure_supplier")
            try:
                h = relay.read_fact(run_id, f"alias:{args['alias']}")
            except Invalid:
                return relay.record_stop(run_id, "UNKNOWN_ALIAS", verb="ensure_supplier")
            seen_handles.add(h["handle"])
            result = {"handle": h["handle"], "alias": t.alias, "revision": h["revision"]}
        elif name == "propose_ensure":
            proposals += 1
            if proposals > 1:
                return relay.record_stop(run_id, "REPEATED_PROPOSAL", Disposition.DENY, verb="ensure_supplier")
            extra = {k: v for k, v in args.items() if k not in ("evidence", "terms")}
            return relay.propose(run_id, "ensure_supplier", {"terms": args.get("terms"), **extra},
                                 [args.get("evidence", "")], tool_call_id=tid, reason_code="MODEL_PROPOSAL")
        else:
            return relay.record_stop(run_id, "UNKNOWN_TOOL", Disposition.DENY, verb="ensure_supplier")
        messages.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid,
                                                      "content": str(result)}]})
    return relay.record_stop(run_id, "TURN_LIMIT", verb="ensure_supplier")
