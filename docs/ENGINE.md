# Relay v2 — did the agent finish the job?

Relay checks approved requests against the purchasing system. It explains missing work where evidence exists and helps a reviewer repair the affected records. It was built from `Relay-Build-Guide-v2.pdf` in this folder (ContextCon Build, Bengaluru, 19 Dec 2026). The v1 guide is kept alongside it. Start at the repository `README.md`.

**Demo story (case W1, batch B1, register R1).**

* Two suppliers were approved: G1 Aster Tools → V01 and G2 Aster Services → V02, both on net30.
* The workers use a stale alias table that sends Services to V01. They finish with no failed call.
* Relay's independent scan reads R1 and the destination through a separate connection. It reports **G1 verified, G2 missing**, before anyone touches the alias table.
* G2's receipt then explains why: D2 read Services@1 → V01 and reused S1 without writing.
* The operator confirms Services → V02 (Services@2). R1 is never edited.
* The preview marks D2–D5 stale, keeps D1 and D6 (PO-8) as unchanged controls, and makes zero destination writes.
* After approval, apply runs three steps. It pauses PO-7, releases H7 only after the pause is verified, and registers V02 without purchase approval. N7 is escalated, because a sent notice cannot be unsent.
* A fresh scan then verifies **2 of 2** requests and the budget returns to ₹1,00,000. Replaying the plan adds **0 keys and 0 versions**.

## Time Travel — "If the agent had known this earlier, what would have happened?"

Relay is also a versioned decision-dependency and recovery engine. It is the **Time Travel** tab, built on the same journal, rules and repair engine:

1. **Versioned evidence registry.** `facts` and `heads` keep every version of every fact. `evidence_meta` adds the fact type, the entity, `effective_from`/`effective_until`, the change type (`HISTORICAL_CORRECTION`, `NEW_INFORMATION`, `POLICY_CHANGE`, `DISPUTED_EVIDENCE`) and the verification status. Old versions are never overwritten. Facts recorded before this existed get derived metadata, marked `derived_meta`, and nothing is invented. Decision coverage is `FULL`, `PARTIAL` or `UNKNOWN`. The approved register shows as read-only evidence.
2. **Decision dependency graph.** These come from the existing `edges` table: hard edges are `VERIFIED_DEPENDENCY`, worker-visible context is `POSSIBLE_INFLUENCE`. Runs, goals, effects, register rows and plan steps add the typed nodes `INTENT`, `EVIDENCE`, `AGENT_RUN`, `DECISION`, `EXTERNAL_EFFECT`, `BUSINESS_OBLIGATION`, `MISSING_ACTION` and `RECOVERY_ACTION`. They add the relationships `CONSUMED`, `DERIVED_FROM`, `DEPENDS_ON`, `REUSED`, `TRIGGERED`, `PRODUCED`, `SUPPRESSED`, `FULFILLS`, `SUPERSEDES` and `COMPENSATES`. Every edge carries its provenance, timestamp and evidence version. The traversal is the existing BFS (visited set, cycle check, witness paths, O(V+E) over the reachable graph), started from every version whose value differs from the proposal.
3. **Two-stage correction.** `simulate` builds an isolated overlay: nothing is committed, and the destination write count is asserted to be zero. Effective dates decide which decisions the change applies to, so present-day news does not invalidate the past. `confirm` appends the new version (the old one is kept, and the expected revision is checked). It marks only applicable decisions stale, which stale-input checks already stop from feeding new work, and asks the repair engine for a plan. `cancel` changes nothing.
4. **Counterfactual replay.** For each affected decision, in topological order (Kahn), Relay re-runs the **recorded rule version** with only the corrected evidence and the recomputed parents swapped in. Results are classed `DETERMINISTIC`, `POLICY_DERIVED`, `MODEL_ESTIMATE` (model-mode or possible-influence only: never eligible for automatic recovery) or `UNRESOLVED`. Assessments (`VALID`, `INVALIDATED`, `UNCHANGED_AFTER_REPLAY`, `REQUIRES_REVIEW`, `INSUFFICIENT_EVIDENCE`, `SUPERSEDED`, and `RECOVERED` once recovery is done) live in their own table. Receipts are never rewritten. A newly required action (`ADDED`) is found even when the original run made no write.
5. **Missing-action discovery.** It compares the register's obligations, an independent destination snapshot and the receipts, plus the counterfactual obligations. Findings are `MISSING_ACTION`, `INCORRECT_ACTION`, `UNEXPECTED_ACTION`, `DUPLICATE_ACTION`, `INVALID_REUSE`, `STALE_DECISION`, `UNVERIFIED_OUTCOME` and `UNKNOWN_CAUSE` ("Expected operation is missing. The execution cause is unknown."). An incomplete read gives UNKNOWN, never MISSING.
6. **Impact report.** Counts of examined, direct, indirect, affected, unaffected and uncertain decisions; agents; missing and incorrect effects; reversible and irreversible effects. Money is reported from current destination reads as reserved, committed, transferred and potential exposure. A draft and its hold are one exposure (₹45,000, not ₹90,000).
7. **Selective recovery.** The existing digest-bound plans gain typed operations: `CREATE_MISSING`, `PAUSE`, `RELEASE`, `MANUAL_REVIEW`, `NO_ACTION` and `UNSUPPORTED`. Each carries its ID, decision, target, expected version, preconditions, desired state, permission, approval, verification, idempotency key, dependencies and risk. A stale plan is refused and refreshed from current state, never patched.
8. **Crustdata as external evidence.** `POST /company/identify` takes a name, a domain or `crustdata_company_ids` (an integer). Results are stored in `external_evidence` with source, timestamp, candidates and confidence. The investigation panel compares the internal mapping, the agent's resolution, the register and the public candidates. Public matches are advisory only. Simulated (fictional) and live results are labelled separately.

**Time Travel API** (all scoped to `/cases/{id}`; same table in `tt_routes.py` for the server and the in-browser build):

| Route | Purpose |
|---|---|
| `GET /evidence` (`?q=`), `GET /evidence/{key}`, `/versions`, `/dependencies`, `POST /evidence/investigate` | Registry, history, consumers, outside evidence |
| `POST /corrections/simulate` · `POST /corrections/{sid}/confirm` · `POST /corrections/{sid}/cancel` | Two-stage correction |
| `GET /simulations`, `GET /simulations/{sid}` (+ `/impact`, `/graph`, `/diff`), `POST /simulations/{sid}/replay` | Read-only analysis |
| `POST /discover` | Three-source missing-action discovery (optionally with `simulation_id`) |
| `POST /recovery/preview`, `GET /recovery/{pid}`, `POST /recovery/{pid}/approve`, `/execute`, `/refresh`, `/verify`, `GET /recovery/{pid}/outcome` | Recovery control and verified outcome |
| `GET /incidents/{iid}/report` | Sanitized incident report with the Time Travel summary |

Status codes: 404 for an unknown or other-case resource, 409 for stale revisions, simulations or plans, 422 for invalid or read-only evidence, 403 for denied actions.

**New tables** (in `relay.db`, created on first use): `evidence_meta`, `simulations`, `assessments`, `external_evidence`. No existing table changed shape.

## Run it

```bash
python3 -m venv .venv && source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest -q
python -m uvicorn api:app --host 127.0.0.1 --port 8000 --workers 1
# open http://127.0.0.1:8000
```

Data lives in `./data/` (`relay.db` journal, `dest.db` sandbox). **New case** keeps older cases. Pick *Scale batch (100)* in the header to run the page 7 fixture as a separate read-only check.

| Environment variable (names only) | Effect |
|---|---|
| `RELAY_DATA_DIR` | Location of the two databases (default `./data`) |
| `CRUSTDATA_API_KEY` | Enables the **Live Crustdata** lookup: one click per lookup, cached per identifier, at most 2 live calls per server session |
| `ANTHROPIC_API_KEY`, `RELAY_MODEL` | Opt-in `mode=model` for the G2 sourcing worker (`pip install anthropic`). Without a key, model mode returns `MODEL_UNAVAILABLE` and never falls back silently |

## Hosted copy (no install)

`python build_site.py` writes `site/`, a static build of the same console. There, the **same Python engine** runs in the browser through Pyodide 0.27.7, on in-memory SQLite. `browser_api.py` serves the same routes as `api.py`, without HTTP. The Pyodide runtime and wheels are bundled as the page's own files because hosted pages can only fetch from their own origin. Archives are shipped as base64 `.txt` and Python modules as `.py.txt`, because the host serves only some file types. Live Crustdata and model calls need the local server, and the hosted report export copies to the clipboard. Each browser tab gets its own fresh cases.

## What is where

| File | Role |
|---|---|
| `fixtures/register_r1.json` | Frozen approved register R1, owned by the procurement reviewer |
| `fixtures/worker_mappings.json` | The worker alias table, owned by the automation engineer and deliberately stale |
| `fixtures/tasks_w1.json` | The six input tasks and policy P1. These are inputs only, never answers |
| `contracts.py` | Enums, Pydantic models and scenario builders (W1, scale) |
| `register.py` | Imports and validates R1, stored apart from worker facts |
| `scan.py` | Pure `compare(requests, snapshot)` → VERIFIED / MISSING / CONFLICT / UNKNOWN. Scans and findings are append-only. Receipts only *explain* a finding |
| `journal.py`, `sandbox.py`, `tools.py`, `rules.py` | Journal with facts, decisions and edges; sandbox destination with atomic keys and a destination revision; dispatcher; pure rules |
| `workers.py` | Three scripted roles. `/run` executes, reconciles and scans once. A repeat key is idempotent |
| `repair.py` | Correction anchored to a current finding, traversal with witness paths, overlay re-evaluation, digest-bound plan, approve or reject, conditional apply, fresh scan, replay |
| `evidence.py`, `model_agent.py` | Optional Crustdata Company Identify and live-model worker |
| `views.py`, `browser_api.py`, `build_site.py` | Shared state/report views; the in-browser route dispatcher; the hosted-site builder |
| `timetravel.py`, `tt_routes.py` | Evidence registry, simulate/confirm/cancel, counterfactual replay, impact, diff, typed graph, discovery, recovery view, outcome, Crustdata investigation; the shared route table |
| `api.py`, `static/` | Same-origin API and the console: Check, Investigate, Review the fix, Prove it, and **Time Travel** (`static/tt.js`, `static/tt.css`) |

**API** (scoped to `/cases/{id}` after `POST /cases {"scenario":"aster"}`):

* `POST /run`, `POST /scan`, `GET /state`, `GET /findings/{fid}`, `POST /identify`
* `POST /correct` (finding_id, alias, expected_alias_rev, new_vendor, evidence_ref, reason)
* `POST /preview` (correction_id, scan_id)
* `POST /plans/{pid}/approve` (digest, case_rev, reason, decision), `POST /plans/{pid}/apply` (digest)
* `GET /report`

Errors return `{code, message, retryable}`: 403 unauthorized, 404 missing, 409 stale or conflict, 422 invalid. The operator is bound on the server. Requests never carry a role, SQL or a step list.

## Tests — `python -m pytest -q` → 86 passed, 2 skipped

* `test_v2_verification.py` covers guide rows 01–09:
  * **01 Baseline.** G2 is missing before correction.
  * **02 Silent omission.** With no receipt, the cause shows as unknown and no repair is offered.
  * **03 Equal totals.** With an unrelated vendor present, G2 is still missing. Also covers the legitimate duplicate, wrong terms, multiple rows and ambiguous ID cases.
  * **04 Bad read.** A timeout or a partial read gives UNKNOWN and blocks repair. Statuses don't depend on receipts or the alias table, and the shared-wrong-ID limitation is documented.
  * **05 Impact.** A full snapshot is unchanged by preview. Outdated scans, cycles and missing proof block repair.
  * **06 Authority.** Worker corrections, wrong revisions, wrong evidence, altered digests and rejected plans are all refused.
  * **07 Drift.** H7 changed after approval or just after the pause leads to STALE or PARTIAL, with H7 untouched.
  * **08 Racing applies.** One mutation per step.
  * **09 End state.** Zero new keys or versions on replay.
  * The file also runs the 100-request scale batch.
* `test_acceptance.py` covers the dispatcher, agent misbehaviour, lost replies, renamed IDs and shuffled tasks.
* `test_api_and_adapters.py` covers the HTTP contract, Crustdata mocks (cache and cap included) and mocked model-worker cases.
* `test_ui.py` drives the browser path. It is skipped without Playwright.
* `test_time_travel.py` holds the 15 Time Travel requirements plus an API contract test:
  1. affected decisions are found;
  2. an unrelated decision is unchanged;
  3. a present-day update is not retroactive;
  4. simulation makes zero writes;
  5. receipts and original evidence are immutable;
  6. an incorrect dedup becomes a new registration;
  7. a missing obligation is found with no receipt;
  8. an incomplete read is UNKNOWN;
  9. model-dependent decisions are not deterministic and authorize no recovery;
  10. a sent notice is escalated;
  11. an outside change after approval makes the plan stale;
  12. repeated execution adds nothing;
  13. a lost reply is settled by readback;
  14. renamed IDs and amounts work;
  15. Crustdata failures don't break the offline demo.

Every recovery assertion reads `dest.db` through a separate read-only connection.

## Known limits

* A matching destination proves consistency with **R1**, not truth. If R1 and the alias table share the same wrong ID, the checker reports VERIFIED (see `test_04b`). Contested evidence goes to a human.
* The repair guarantee relies on the sandbox's atomic key storage and on readback. The journal and the destination don't share a transaction.
* The batch audits supplier onboarding only. Orders, holds and notices are followed for recovery, not audited independently.
* There is one trusted local operator. Don't expose the server.
* Time Travel replays the four recorded rules (supplier identity/dedup, draft eligibility, budget reservation, notification). A decision without recorded inputs, or one made in model mode, is reported as uncertain and is never replayed as if deterministic.
* Edge timestamps and provenance are derived from the decision that recorded the edge; the existing `edges` table did not change shape.
* Simulation covers one fact at a time. Multiple simultaneous corrections, a time slider and larger batch replay are not built.
* The approved register is read-only evidence. Relay does not simulate changes to it.

## Dependencies

FastAPI, Uvicorn, Pydantic, HTTPX, pytest and SQLite (stdlib). Optional: Anthropic SDK, Playwright. All companies and IDs are fictional.
