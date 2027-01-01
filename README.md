# KaryaTrail

[Kārya](https://sanskrit.uohyd.ac.in/SKT/MW/62.html) means work to be done. The trail connects the original request to the agents’ answers, your approval and the receipt from the destination.

## Agent workspace

[Connect your projects](http://127.0.0.1:8765/work#connect) · [Desktop setup and privacy](docs/MEMORY.md)

On macOS, open **Connect agents.command** after creating your owner account. Choose project folders once, then review the connections in KaryaTrail.

[Try the interactive agent demo](http://127.0.0.1:8765/#demo) to walk through an engineering, sales or procurement approval. The examples run in your browser and never send messages.

KaryaTrail brings Knuten memory into Relay’s supervised agent workflows. Bring in a message or issue, assign specialists across providers, approve an exact action and verify what the destination saved. A change to a selected Knuten decision blocks delivery until you review a new run.

[Sign-in and workspaces](docs/IDENTITY.md) · [Local, Claude, Codex and OpenAI](docs/PROVIDERS.md) · [Import a source](docs/SOURCES.md) · [GitHub, Gmail and Slack](docs/ACTIONS.md)

[Set up Relay and Knuten](docs/WORKSPACE.md) · [Run your first team](docs/AGENT-WORKFLOWS.md) · [Share memory over MCP](docs/MEMORY.md) · [Tryton rehearsal](docs/TRYTON-REHEARSAL.md)

After setup, double-click **Start Relay.command** on macOS or run `python -m cutover` in the configured environment. Use the [one-time owner setup](http://127.0.0.1:8765/signin#join) with the private code in `~/.relay-cutover/owner-setup.txt`. Open the [workspace](http://127.0.0.1:8765/work) or [monitor all runs](http://127.0.0.1:8765/work#monitor).

| Channel | Work | Deliverable |
| --- | --- | --- |
| General | Editable roles, private Knuten decisions, file handoffs, CSV arithmetic and public GitHub issue snapshots | Reviewed text and individual contributions |
| Sales | Public organization research, topic discovery, account notes and outreach drafts | CRM spreadsheet and unaddressed EML drafts |
| Procurement | Supplier authority, competing quotes, deadlines, budget and optional temporary ERP readback | Draft purchase request with a review record |

This is a self-hosted, single-process application. Members can run local teams. Only owners can approve work, opt into remote processing and authorize external actions. A run decision alone does not send anything. No arbitrary shell or live ERP writes are exposed to a model. Every workspace member can see that workspace’s evidence and delivery records. Review model output for factual accuracy.

For the automated test suite run `python -m pytest tests -q`. To exercise configured integrations with a temporary journal and the fictional register, run `python -m workroom.smoke`.

## Optional workspace tool · Invoice checks

Two invoices can land under the wrong suppliers while every balance still matches. Use **Invoice checks** in the workspace sidebar to catch those swaps, inspect the evidence and check a corrected export for new errors. Everything runs locally.

On macOS use **Start Relay.command**, or run `python -m cutover` after installing requirements. Open the [invoice guide](http://127.0.0.1:8765/cutover) for the walkthrough, [try the invoice sample](http://127.0.0.1:8765/review#demo) or [open saved reviews](http://127.0.0.1:8765/review). See the [operator guide and example files](docs/CUTOVER.md). Use **Stop Relay.command** to stop the Mac launcher.

## ContextCon agent sandbox

Relay sits between a company's AI agents and the business systems they change. It checks whether the business outcome is actually right, traces a wrong outcome back to the decision that caused it, and recovers only the affected records after a person approves.

ContextCon Build, Bengaluru, 19 Dec 2026. Judging answers are in `SUBMISSION.md`.

**Demo video:** [https://drive.google.com/file/d/1om9uhsYFFMeshZB_N7J_ICrm9l0IqpxO/view?usp=sharing](https://drive.google.com/file/d/1om9uhsYFFMeshZB_N7J_ICrm9l0IqpxO/view?usp=sharing)

Architecture diagram: `docs/Relay-architecture.drawio` (open in draw.io).

## Run the original sandbox

```bash
python3 -m venv .venv && source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest tests -q
python serve.py
```

- Console: http://127.0.0.1:8000
- Agent Studio: http://127.0.0.1:8000/studio
- MCP: http://127.0.0.1:8400/mcp

Click **New case**, then **Run the agent**. Data is written under `./data/` (`relay.db`, `dest.db`). `RELAY_DATA_DIR` changes that directory. No email, ERP, payment, or bank calls.

## What a judge should see

Case W1, batch B1, register R1. Two suppliers are approved: Aster Tools → V01 and Aster Services → V02. The workers' alias table still sends Services to V01, and every call succeeds. Relay's own scan reads the register and the purchasing sandbox on a separate connection and reports **G1 verified, G2 missing**. The receipt shows why: the stale alias was reused and nothing was written for G2.

The operator confirms Services → V02. Preview writes nothing to the destination. After approval, apply pauses the bad order, releases its hold only once that pause is verified, registers V02 without purchase approval, and escalates the notice that was already sent. A fresh scan then verifies **2 of 2**, the budget reads back at ₹1,00,000, and replaying the plan adds **0 keys and 0 versions**.

The same journal powers **Time Travel**: versioned evidence, a dependency graph, a read-only simulation, and selective recovery. The click path is `docs/DEMO.md`. The studio company is `docs/VIRTUAL_COMPANY.md`.

## Where things are

Python modules stay at the repository root so `python serve.py` and `uvicorn api:app` import them directly.

| Path | What it is |
|---|---|
| `serve.py` | Console on :8000 and MCP on :8400, one runtime |
| `api.py`, `static/` | HTTP API and the console (Check, Investigate, Review, Prove, Time Travel) |
| `mcp_server.py`, `agent_sessions.py`, `mcp_examples/` | MCP adapter, session allowlists, example clients |
| `tools.py`, `rules.py`, `workers.py` | Dispatcher, pure rules, scripted workers |
| `journal.py`, `sandbox.py` | Append-only journal and the purchasing sandbox |
| `register.py`, `scan.py`, `fixtures/` | Approved register R1, pure compare, input fixtures only |
| `repair.py` | Correction, preview, approve, apply, replay |
| `timetravel.py`, `tt_routes.py` | Counterfactual replay and recovery routes |
| `contracts.py` | Enums and scenario builders. Shared contract |
| `tests/` | Acceptance, verifier rows 01–09, API, Time Travel, UI |
| `docs/ENGINE.md` | API, Time Travel routes, guarantees, known limits |
| `docs/where-relay-sits.html` | Open in a browser: where Relay sits among the agents |
| `demo/` | Local demo cuts. Not committed (large binaries) |

`CRUSTDATA_API_KEY` turns on a live company lookup (cached, capped). `ANTHROPIC_API_KEY` turns on `mode=model`. Without those keys the demo stays offline and says so.

## Tests

`python -m pytest tests -q` covers the verifier rows (baseline miss, silent omission, equal totals, bad reads, impact, authority, drift, racing applies, end state), the dispatcher, the HTTP contract, and the Time Travel requirements. UI tests skip unless Playwright is installed. Recovery checks read `dest.db` on a separate connection. Fixtures are inputs, never seeded answers.
