# Relay: hackathon submission answers

## The job your product does, in one sentence
Relay sits between a company's AI agents and the business systems they change. It checks whether the business outcome is actually right, traces a wrong outcome back to the one decision that caused it across agents, and recovers only the affected records after a person approves.

## Approaches you considered
- **Tracing and observability wrapper.** Log every agent and tool call, then show the traces.
- **An LLM judge that grades agent logs.** A model reads transcripts and decides whether the run was correct.
- **Full rollback and re-run.** When something is wrong, undo the batch and run the pipeline again.
- **Workflow-engine compensation (sagas).** Predefine an undo step for every forward step and run them in reverse.
- **MCP proxy in front of existing MCP servers.** Forward agents' calls to whatever servers already exist, and record them on the way through.
- **Typed tool registry on our own dispatcher.** Relay serves the tools itself and records every read, decision and write. *(chosen)*
- **Live LLM agents only** vs. **deterministic reproducible workers** that make the same real MCP calls. *(both built; reproducible mode is the default)*
- **Journal of evidence, decisions and effects, plus verification against an independent source of truth, counterfactual replay with pure rules, and digest-bound selective recovery.** *(chosen core)*

## What worked and what didn't
- **Tracing wrapper.** It worked for seeing calls, but it can't tell a wrong outcome from a right one: in our case every call succeeded and the result was still wrong (0 failed tool calls, 1 of 2 suppliers missing). Not picked as the core; the event stream covers the visibility part.
- **LLM judge on logs.** Not picked. It grades what agents *say* they did, so a stale input that the agent believed is invisible to it. It is also non-deterministic and hard to audit. We made it a rule never to derive the expected business requirements from MCP logs.
- **Full rollback and re-run.** Not picked. It touches unaffected work, and it repeats irreversible effects such as sent notifications. It also risks duplicates.
- **Sagas.** Partly useful: our recovery steps are compensations. But sagas need the failure to be known at the step that failed. Here nothing failed, and the cause sat three agents upstream, so we needed lineage first.
- **MCP proxy.** Not picked for now. Forwarding to arbitrary servers means trusting tools we can't type or check, and the spec forbids unrestricted tool forwarding. A typed registry lets Relay record the evidence each call consumed and the effect it caused.
- **Chosen design, and why it worked.**
  - Every call goes through `tools.Relay`, which writes facts, decisions, edges and effects to a journal. That gives lineage across agent handoffs.
  - The verifier compares the sandbox with the approved register, not with the logs, which is how it caught the false success.
  - The rules are pure, so time travel can replay recorded decisions with corrected evidence and write nothing.
  - Recovery plans are bound to a digest and approved by an operator. Their steps are version-checked and idempotent, so a replay makes 0 additional writes.
  - Measured on the recorded run: 22 MCP calls, 0 failed, 6 decisions; G2 missing, then recovered; budget read back at ₹1,00,000; replay with 0 writes.
- **Live vs. reproducible agents.**
  - Live mode is wired: a bounded tool-use loop over the Anthropic API for Scout and Forge, while Ledger stays deterministic. It is tested only with a stub model, because no API key was available.
  - Reproducible mode makes the same real MCP calls with deterministic workers, so the demo is repeatable. The UI and the video label it as reproducible, not as live LLM decisions.

## Where does it still need a person?
**On its own today:** once the operator has issued agent tokens, Relay binds their sessions to roles and allowlists. It records every call, verifies outcomes against the register, traces a discrepancy to its root decision, simulates the corrected run with 0 writes, and builds a recovery plan.

**A person still steps in to:**
- issue agent tokens and start runs as the operator;
- decide what the source of truth is (the approved register);
- confirm a proposed evidence correction;
- approve the recovery plan, which is bound to its digest. Agents can't approve their own corrections or recovery;
- handle irreversible effects. A notice that was already sent can't be unsent, so it becomes a review task;
- judge public company-identity evidence. Crustdata results are advisory only and never change a mapping by themselves.

**Not yet proven:** live mode with a real model has not been run. Crustdata is simulated unless a key is set, and it has not been called live.

## Models and tools you used
- **Backend:** Python 3, FastAPI, Uvicorn, SQLite (journal `relay.db`, sandbox `dest.db`), Pydantic.
- **MCP:** the official `mcp` Python SDK (2.3), with Streamable HTTP at `127.0.0.1:8400/mcp` and stdio, using the low-level `Server` and transport security limited to localhost.
- **Models:** Anthropic Messages API for optional live agents. The model defaults to `claude-sonnet-5-5` and can be overridden with `RELAY_MODEL`.
- **External data:** Crustdata Company Identify API (optional, advisory; simulated without `CRUSTDATA_API_KEY`).
- **Front end:** plain HTML, CSS and JavaScript for the Agent Studio and Time Travel console, with Server-Sent Events. The hosted demo runs the Python core in the browser with Pyodide.
- **Testing and video:** pytest, Playwright (browser end-to-end test and screen capture), Remotion 4, ffmpeg, and Piper TTS with a local stock voice.
- **Built with:** Claude as the coding assistant.

## GitHub repo
https://github.com/lokendra005/Relay

History starts with the session commits on `main`. `.env` and database files are gitignored. Demo MP4s stay local under `demo/` and are not in the repo.

## Demo video
Upload `demo/Relay-Story.mp4` (shorter cut: `demo/Relay-Harbourline.mp4`) to unlisted YouTube or Google Drive. Set sharing to "Anyone with the link" and paste the link here.

## Diagram
Open `docs/where-relay-sits.html` in a browser. Hosted copy, once sharing is set to anyone with the link:

https://claude.ai/artifact/42FHcijCVYbzPXUzkBgJ7p

## Anything written before 11:00 AM?
- **Provided as specifications, not code:** the Relay Build Guide PDFs (v1 and v2) and the later spec attachments for Time Travel, MCP, Agent Studio and the demo video.
- **Open-source libraries used as-is:** FastAPI, Uvicorn, Pydantic, httpx, `mcp`, pytest, Playwright, Remotion, React, Pyodide, ffmpeg and Piper, with the stock `en_US-lessac-high` voice.
- **No starter code or earlier project code was reused,** as far as this build session knows. The code was written during the session.
- **We can't verify exact timestamps from here.** Please confirm that nothing in the repo was written before 11:00 AM.
