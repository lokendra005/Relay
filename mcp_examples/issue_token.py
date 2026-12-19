"""Operator helper: create a case and issue one agent credential over the local control plane.

    python mcp_examples/issue_token.py SOURCING_AGENT G1      # prints export lines for your shell
Roles: ORCHESTRATOR, SOURCING_AGENT (G1/G2), PROCUREMENT_AGENT (G3/G5/G6), FINANCE_AGENT (G4), RELAY_REVIEWER.
The token is printed once and is valid for 30 minutes.
"""
import json
import os
import sys
import urllib.request

API = os.environ.get("RELAY_API_URL", "http://127.0.0.1:8000")


def post(path, body):
    req = urllib.request.Request(API + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())


role = sys.argv[1] if len(sys.argv) > 1 else "SOURCING_AGENT"
req = sys.argv[2] if len(sys.argv) > 2 else ("G1" if role.endswith("_AGENT") else None)
case = os.environ.get("RELAY_CASE") or post("/cases", {"scenario": "aster", "label": "external-agent"})["case_id"]
s = post(f"/cases/{case}/agent-sessions", {"agent_id": f"external-{role.lower()}", "role": role, "request_id": req})
print(f"export RELAY_CASE={case}")
print(f"export RELAY_AGENT_TOKEN={s['token']}")
print(f"# {role} for {req or 'case-level tools'} · allowed: {', '.join(s['allowed_tools'])}", file=sys.stderr)
