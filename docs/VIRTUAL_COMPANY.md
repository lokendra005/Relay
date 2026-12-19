# Relay Agent Studio — Meridian Industries

A live, multi-agent virtual company whose agents work **only through Relay's MCP server**, watched by Relay. Open it at **http://127.0.0.1:8000/studio**.

## Start

```bash
python3 -m venv .venv && source .venv/bin/activate
python -m pip install -r requirements.txt
RELAY_DATA_DIR=./demo-data python serve.py      # isolated demo storage; never touches ./data
# console  http://127.0.0.1:8000     studio  http://127.0.0.1:8000/studio     MCP  http://127.0.0.1:8400/mcp
```

Presentation: `http://127.0.0.1:8000/studio?present=1`. Fullscreen comes from the ⛶ button in the dock. For recording, `?record=1` hides the dock and clock. Add `&speed=2` to set the playback speed, and `&case=MERIDIAN-001` to replay a recorded run.

## The company

| Agent | Role (MCP session) | What it does | Tools it can discover |
|---|---|---|---|
| **Atlas** | `ORCHESTRATOR` | Reads the assigned requests over MCP, delegates each one, passes references, tracks completion | `list_assigned_tasks`, `get_execution_status` |
| **Scout** | `SOURCING_AGENT` | Reads the operational mapping, looks up public company evidence, checks the registry, ensures the supplier | `read_supplier_mapping`, `search_company`, `find_existing_supplier`, `ensure_supplier` |
| **Forge** | `PROCUREMENT_AGENT` | Receives the supplier reference, checks eligibility, drafts the order, sends the internal notice | `get_supplier_details`, `get_purchase_eligibility`, `create_purchase_order`, `get_purchase_order`, `simulate_internal_notification` |
| **Ledger** | `FINANCE_AGENT` | Verifies the order reference, reads funds, reserves budget, confirms the hold | `get_purchase_order`, `get_available_budget`, `reserve_budget`, `get_reservation`, `get_financial_summary` |
| **Relay** | independent | Verifies the approved register against the destination, investigates, simulates, recovers | operator control plane and `RELAY_REVIEWER` |

**Business data (sandbox, fictional).**
* **Opening budget:** ₹1,00,000.
* **Approved register R1 (independent):**
  * Aster Tools → **V01**, approved for registration and purchasing.
  * Aster Services → **V02**, approved for registration only.
* **Operational mapping (stale input data):** Tools → V01 and Services → **V01**.

No live model is told to make a mistake. The disagreement is in the data.

## How an agent actually runs

`company.py` (Atlas) runs in a background thread with its own event loop:

1. It issues each agent a short-lived credential for **one** assigned request, on the operator control plane.
2. The agent opens its own MCP client session over Streamable HTTP, runs `initialize` and `tools/list`, then makes `tools/call` requests.
3. Each call goes through Relay's trusted dispatcher, the recorded rule version, a decision receipt, the sandbox write and an independent readback.

Agents never import business functions or open the databases. References move between agents as `AGENT_HANDOFF` events ("Supplier S1 resolved", "PO-7 created", "H7 reserved ₹45,000").

**Modes**, labelled in the header and never switched silently:

* **Reproducible scenario.** Deterministic workers make real MCP calls (22 per run) against the stale mapping. Scout reuses S1 for Services, because the backend finds a supplier under V01 with the same terms. That gives the intended failure without fabricating anything.
* **Live agents.** Scout and Forge pick their tools with a model:
  * the model is `RELAY_MODEL`, default `claude-sonnet-5-5`;
  * each agent gets at most 8 turns, with a 45-second timeout per turn;
  * tool_use and tool_result stay associated;
  * only observable calls are recorded, no reasoning.

  Ledger keeps its deterministic financial policy. This mode needs `ANTHROPIC_API_KEY` and the `anthropic` package. Without them the option is disabled, with the reason shown. A live model may resolve the identity correctly, and that result is kept as it is. The loop wiring is tested with a scripted stand-in model (`tests/test_mcp.py`). It has **not** been run against a real model in this environment, because no key was available.

**Expected reproducible result**, computed by the handlers:
* one supplier (S1 · V01);
* drafts PO-7 ₹45,000 and PO-8 ₹5,000;
* hold H7 ₹45,000;
* ₹55,000 available;
* notice N7 sent;
* independent verification then shows Aster Services · V02 **missing**.

## The studio

* **Operations floor.**
  * Owner instruction and **Run Company**.
  * Atlas, then Scout, Forge and Ledger, each showing its current operation, the evidence it consumed, its result and its history.
  * The **Relay MCP** layer: sessions, a live `tools/call` ticker, and call, failure and decision counts.
  * The four business systems: company intelligence (Crustdata, labelled *simulated · fictional* unless live), supplier registry, procurement and the financial ledger.
  * Packets travel agent → MCP → system → back, and handoffs travel between agents. Every packet is a recorded event.
  * Balances animate only to values the destination read back.
* **False success.** "All operational agents completed · Failed tool calls 0". Then **Verify business outcome**, which runs the real register scan and gives "Execution completed. Business outcome incomplete. Expected suppliers 2 · Registered 1 · Missing Aster Services LLP", with a ghost row in the registry.
* **Investigation.** It traces backwards from the missing outcome to Scout's REUSE decision and on to the evidence `alias:Services v1`, then forward to PO-7, H7 and N7. The G1 → S1 → PO-8 lane stays visibly unaffected. The panel shows the decision receipt (MCP call ID, evidence version, rule), the approved register row, and the company lookup with its source label.
* **Time travel.** On the decision timeline, pick the identity resolution point: "What if the agent knew this earlier?", with Aster Services → V01 crossed out and → V02 beside it. **Simulate corrected execution** runs the existing read-only counterfactual engine; the timeline rewinds on screen only. The original and corrected paths show side by side, with:
  * affected and unaffected decisions;
  * newly required operations;
  * incorrect effects;
  * money exposed, counted once;
  * irreversible effects.
* **Recovery.** Confirm the correction (v2 is appended, v1 kept), approve, then execute. The floor shows the real steps: PO-7 paused, H7 released (balance back to ₹1,00,000 after readback), S2 · V02 registered without purchase approval, N7 escalated, PO-8 and S1 untouched. **Replay recovery** shows the measured additional destination writes, which is 0.
* **MCP inspector** (header button): the endpoint, each agent's discovered tools, and every call's validated request, sanitized response, decision ID, resource effect and latency.
* **Playback.** Pick a run from *Recorded runs* (or use `?case=`). The same engine replays the persisted events. Presentation time is separate from execution time, and the corner clock shows each event's real timestamp. **Space** pauses and resumes.

## Tests

```bash
python -m pytest -q                       # 88 passed
python -m pytest -q tests/test_mcp.py tests/test_studio_ui.py
python mcp_examples/independent_client.py # needs serve.py running
```

`test_mcp.py` covers:
* per-role discovery and execution-time denials;
* credentials, origin checks and session end;
* the company run over MCP, with the destination checked by an independent oracle;
* six decisions linked to their MCP call IDs;
* the REUSE recorded as a suppressed action;
* verification, including a run where the missing work made no MCP call at all;
* read-only simulation, recovery and replay with 0 new keys;
* event playback and deduplication;
* the live loop driven by a stand-in model.

`test_studio_ui.py` drives the whole studio flow in Chromium, then replays the recorded run to the same end state.

## Environment variables (names only)

`RELAY_DATA_DIR`, `RELAY_API_PORT`, `RELAY_MCP_PORT`, `RELAY_MCP_URL`, `ANTHROPIC_API_KEY`, `RELAY_MODEL`, `CRUSTDATA_API_KEY`. No key is ever sent to the browser, recorded in an event or shown in the studio.
