# Relay MCP server

Relay is a standards-compatible MCP server. External agents call sandbox business tools through it. Every call is authorized for the agent's assigned role and request, recorded as evidence or a decision receipt, and independently verifiable. The server is an **adapter** onto the existing runtime. It adds no second implementation of any business operation:

```
External agent → MCP client → Relay MCP server (mcp_server.py)
  → agent session binding + tool allowlist (agent_sessions.py)
  → trusted dispatcher (tools.Relay: handles, policy checks, rules.py)
  → decision receipt (journal) → sandbox destination (sandbox.py) → independent readback
  → execution events (journal `events`) → SSE stream / playback
```

* **SDK:** the official MCP Python SDK (`mcp`; 2.3.0 was verified here), using its low-level `Server` so that tool discovery can be filtered per session. The protocol version is negotiated at `initialize`. The SDK used here negotiated `2025-11-25` with its own client.
* **Transport:** Streamable HTTP at `http://127.0.0.1:8400/mcp`, on localhost only. DNS-rebinding protection allows only localhost `Host` and `Origin` values. **stdio** is also supported, with the credential taken from `RELAY_AGENT_TOKEN`.
* **Not exposed:** arbitrary code, SQL, shell, file access, proxying to other servers, register edits, correction confirmation, recovery approval and recovery execution. Those last three stay on the operator control plane (the local API). No downstream MCP proxy is implemented.

## Start

```bash
python3 -m venv .venv && source .venv/bin/activate
python -m pip install -r requirements.txt            # includes mcp
RELAY_DATA_DIR=./demo-data python serve.py           # console :8000, Agent Studio :8000/studio, MCP :8400/mcp
```

`python mcp_server.py` runs the MCP server alone on :8400 against the same `RELAY_DATA_DIR`. `RELAY_AGENT_TOKEN=… python mcp_server.py --stdio` runs it over stdio.

## Credentials and sessions

An operator issues one short-lived credential (30 minutes) per agent per assigned business request:

```bash
curl -s -X POST localhost:8000/cases -H 'content-type: application/json' -d '{"scenario":"aster"}'
curl -s -X POST localhost:8000/cases/W1-001/agent-sessions -H 'content-type: application/json' \
     -d '{"agent_id":"my-scout","role":"SOURCING_AGENT","request_id":"G1"}'
# or: eval "$(python mcp_examples/issue_token.py SOURCING_AGENT G1)"
```

The server binds the workspace, case, run, agent ID, role, goal, parent run and allowed tools. Agent-supplied role or case values are ignored. Only a SHA-256 of the token is stored. Tokens never appear in events, call records or the studio.

| Role | Tools |
|---|---|
| `ORCHESTRATOR` | `list_assigned_tasks`, `get_execution_status` |
| `SOURCING_AGENT` | `search_company`, `read_supplier_mapping`, `find_existing_supplier`, `ensure_supplier` |
| `PROCUREMENT_AGENT` | `get_supplier_details`, `get_purchase_eligibility`, `create_purchase_order`, `get_purchase_order`, `simulate_internal_notification` |
| `FINANCE_AGENT` | `get_purchase_order`, `get_available_budget`, `reserve_budget`, `get_reservation`, `get_financial_summary` |
| `RELAY_REVIEWER` | `get_execution_status`, `get_decision_history`, `get_recorded_evidence`, `get_dependency_graph`, `verify_business_outcome`, `get_discrepancies`, `simulate_evidence_correction`, `get_impact_analysis`, `preview_recovery`, `get_financial_summary` |

Tools are filtered at `tools/list` and checked again on every `tools/call`. The dispatcher then applies its own role, scope, handle-binding and policy checks. Errors come back as MCP tool errors with `{code, message, retryable}`, for example `TOOL_NOT_PERMITTED`, `INVALID_ARGUMENTS`, `HANDLE_NOT_BOUND_TO_RUN`, `STALE_INPUT` or `UNAUTHENTICATED`.

**Evidence handles.** Read tools return handles, for example `read_supplier_mapping → evidence_handle`. Write tools accept only handles created in the same run. That is how each decision records the exact evidence version it consumed, and how observed dependencies (`VERIFIED_DEPENDENCY`) are kept apart from context the agent merely saw (`POSSIBLE_INFLUENCE`). No model reasoning is captured.

## What gets recorded

* **`mcp_calls`:** one row per call, holding the call ID, MCP transport session, agent, role, run, request, validated arguments, status or error, sanitized result, decision ID, parent decisions, consumed evidence, resource, resource version, write performed, retry flag, timestamp and duration.
* **Decision receipts:** every write tool goes through `Relay.propose`. The decision's `tool_call_id` is the MCP call ID. A tool that reuses an existing supplier still produces a receipt: `REUSE`, with no write, linked to the request's goal.
* **Events** (journal `events`, each with a stable `evt_<seq>` ID, sequence number, timestamp and `run_id`): `MCP_SESSION_CONNECTED`, `TOOLS_DISCOVERED`, `AGENT_STARTED`, `TOOL_REQUESTED`, `TOOL_AUTHORIZED`, `TOOL_EXECUTED`, `TOOL_FAILED`, `EVIDENCE_CONSUMED`, `DECISION_RECORDED`, `ACTION_SUPPRESSED`, `RESOURCE_CHANGED`, `AGENT_HANDOFF`, `AGENT_COMPLETED`, `VERIFICATION_STARTED`, `DISCREPANCY_DETECTED`, `IMPACT_ANALYSIS_STARTED`, `REPLAY_COMPLETED` and `RECOVERY_STEP_VERIFIED`.
  * `GET /cases/{id}/events?after=<seq>` serves playback.
  * `GET /cases/{id}/events/stream` serves Server-Sent Events. A reconnect resumes from `Last-Event-ID` without duplicates.

**Independent verification is unchanged.** Expected obligations come from the approved register, actual state from a separate destination snapshot, and receipts only explain. `verify_business_outcome` reports **MISSING** even when the missing work produced no MCP call at all (tested).

## Use it from an MCP host

Claude Code (`.mcp.json`; `${VAR}` expansion is supported in `url` and `headers`), see `mcp_examples/claude-code.mcp.json`:

```json
{ "mcpServers": { "relay": { "type": "http", "url": "${RELAY_MCP_URL:-http://127.0.0.1:8400/mcp}",
    "headers": { "Authorization": "Bearer ${RELAY_AGENT_TOKEN}" } } } }
```

or `claude mcp add --transport http relay http://127.0.0.1:8400/mcp --header "Authorization: Bearer $RELAY_AGENT_TOKEN"`. For stdio, see `mcp_examples/claude-code-stdio.mcp.json`.

## Prove it

```bash
python mcp_examples/independent_client.py     # separate process; HTTP control plane + MCP only, no Relay imports
python -m pytest -q tests/test_mcp.py          # in-process HTTP server on a free port + real MCP client sessions
```

The independent client checks:
* initialize;
* discovery filtered by role;
* a read returning an evidence handle;
* `ensure_supplier` returning a structured result;
* `reserve_budget` rejected with `TOOL_NOT_PERMITTED`;
* invalid arguments rejected;
* the decision receipt's `tool_call_id` matching the MCP call;
* the supplier existing in the destination;
* an unknown credential refused.

## Environment variables (names only)

| Name | Purpose |
|---|---|
| `RELAY_DATA_DIR` | Journal and sandbox location (shared by the API and the MCP server) |
| `RELAY_API_PORT`, `RELAY_MCP_PORT` | Ports for `serve.py` (8000, 8400) |
| `RELAY_MCP_URL` | MCP endpoint used by the studio's agents and the examples |
| `RELAY_AGENT_TOKEN` | Agent credential for stdio mode and host configurations |
| `CRUSTDATA_API_KEY` | Enables `search_company` with `live=true` |
| `ANTHROPIC_API_KEY`, `RELAY_MODEL` | Enable Live Agents mode in the studio |
