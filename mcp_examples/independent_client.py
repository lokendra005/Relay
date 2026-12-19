"""Independent MCP client: proves an external agent can integrate with Relay over the real transport.

Runs in its own process and never imports Relay. It uses only:
  * the operator control plane (HTTP) to create a case, run nothing, and issue one agent credential, and
  * the MCP protocol (Streamable HTTP) for everything the agent does.

    python mcp_examples/independent_client.py            # expects serve.py on 127.0.0.1:8000 / :8400
Exit code 0 when every check passes.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import urllib.request

from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

API = os.environ.get("RELAY_API_URL", "http://127.0.0.1:8000")
MCP = os.environ.get("RELAY_MCP_URL", "http://127.0.0.1:8400/mcp")


def http(method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(API + path, method=method, data=json.dumps(body or {}).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


async def agent(token: str):
    client = create_mcp_http_client(headers={"Authorization": f"Bearer {token}"})
    return client


async def main() -> int:
    checks: list[tuple[str, bool, str]] = []

    def check(name, ok, detail=""):
        checks.append((name, bool(ok), detail))
        print(("PASS " if ok else "FAIL ") + name + (f"  — {detail}" if detail else ""))

    case = http("POST", "/cases", {"scenario": "aster", "label": "independent-mcp-client"})["case_id"]
    ses = http("POST", f"/cases/{case}/agent-sessions", {"agent_id": "external-scout", "role": "SOURCING_AGENT",
                                                         "request_id": "G1"})
    token = ses["token"]
    async with create_mcp_http_client(headers={"Authorization": f"Bearer {token}"}) as hc:
        async with streamable_http_client(MCP, http_client=hc) as streams:
            async with ClientSession(streams[0], streams[1]) as s:
                init = await s.initialize()
                check("initialize over Streamable HTTP", init.server_info.name == "relay",
                      f"protocol {init.protocol_version}, server {init.server_info.name} {init.server_info.version}")
                tools = {t.name for t in (await s.list_tools()).tools}
                check("tool discovery is filtered to the sourcing role",
                      tools == {"search_company", "read_supplier_mapping", "find_existing_supplier", "ensure_supplier"},
                      ", ".join(sorted(tools)))
                m = (await s.call_tool("read_supplier_mapping", {"supplier_alias": "Tools"})).structured_content
                check("read returns an evidence handle", m.get("evidence_handle", "").startswith("h_"),
                      f"Tools -> {m.get('vendor_id')} (mapping v{m.get('mapping_revision')})")
                r = await s.call_tool("ensure_supplier", {"evidence_handle": m["evidence_handle"], "payment_terms": "net30"})
                d = r.structured_content
                check("permitted business tool returns a structured result", not r.is_error and d.get("decision_id"),
                      f"{d.get('disposition')} {d.get('reason_code')} -> {d.get('resource')}")
                denied = await s.call_tool("reserve_budget", {"hold_id": "H7", "order_handle": "h_x", "budget_handle": "h_y"})
                check("unauthorized tool is rejected at execution time", denied.is_error and
                      denied.structured_content["error"]["code"] == "TOOL_NOT_PERMITTED",
                      denied.structured_content["error"]["code"])
                bad = await s.call_tool("ensure_supplier", {"evidence_handle": m["evidence_handle"]})
                check("invalid arguments are rejected", bad.is_error and bad.structured_content["error"]["code"] == "INVALID_ARGUMENTS")
    receipt = http("GET", f"/cases/{case}/decisions/{d['decision_id']}")
    check("a Relay decision receipt exists for the MCP call", receipt["tool_call_id"] == d["call_id"],
          f"decision {receipt['decision_id']} · tool_call_id {receipt['tool_call_id']} · rule {receipt['rule_version']}")
    state = http("GET", f"/cases/{case}/state")
    sup = [x for x in state["destination"]["suppliers"] if x["vendor_id"] == "V01"]
    check("the business resource exists in the destination", len(sup) == 1, f"supplier {sup[0]['supplier_id'] if sup else '-'}")
    try:
        async with create_mcp_http_client(headers={"Authorization": "Bearer rly_not-a-real-token"}) as hc:
            async with streamable_http_client(MCP, http_client=hc) as streams:
                async with ClientSession(streams[0], streams[1]) as s:
                    await s.initialize()
                    await s.list_tools()
        check("unknown credentials are refused", False)
    except Exception as e:
        check("unknown credentials are refused", True, type(e).__name__)
    ok = all(c[1] for c in checks)
    print(f"\n{sum(c[1] for c in checks)}/{len(checks)} checks passed")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
