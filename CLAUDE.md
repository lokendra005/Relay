# Relay — frozen contracts and working rules

Source of truth: `docs/Relay-Build-Guide-v2.pdf` (v1 kept beside it). Run tests with `python -m pytest -q` before and after any change.

## Ownership (one owner per shared file)
* A (engine): `journal.py`, `sandbox.py`, `tools.py`, `rules.py`, `repair.py`, `tests/test_acceptance.py`
* B (surface): `register.py`, `scan.py`, `workers.py`, `api.py`, `static/`, `evidence.py`, `model_agent.py`, `tests/test_api_and_adapters.py`, `tests/test_ui.py`
* Shared, change only by agreement: `contracts.py`

## Dispatcher interface (tools.Relay)
`create_case(scenario)`, `start_run(case, task, mode, parent_run)`, `read_fact(run, key)`, `read_decision(run, request_id)`, `read_budget(run)`, `propose(run, tool, args, handles, tool_call_id, reason_code)`, `record_stop(run, reason)`, `record_no_proposal(run, claim)`, `finish_run(run)`, `reconcile(case)`, `receipt(decision_id)`.

## Repair interface (repair)
`correct(relay, case, CorrectRequest)`, `affected(...)`, `reevaluate(...)`, `preview(relay, case, correction_id)`, `approve(...)`, `reject(...)`, `apply(relay, case, plan_id)`, `plan_view(relay, plan_id)`.

## Status enums (contracts.py)
Disposition `EXECUTE | REUSE | DENY | WAIT | REVIEW | NO_PROPOSAL` · DecisionStatus `CURRENT | STALE | SUPERSEDED | REMEDIATED | ESCALATED` · EffectState `CLAIMED | APPLIED | UNKNOWN | CONFLICT | FAILED` · PlanState `PREVIEWED | APPROVED | REJECTED | APPLYING | PARTIAL | VERIFIED | VERIFIED_WITH_REVIEW | STALE` · StepState `PENDING | DISPATCHED | VERIFIED | UNKNOWN | BLOCKED | OPEN_REVIEW`.

## Business keys
supplier = case + vendor · order = case + purchase request · hold = case + order + purpose · notice = case + notice id · repair step = hash(incident, action, resource, expected version).

## Rules that must not regress
* Never seed completed decisions; fixtures are inputs only.
* No hardcoded decision IDs or affected lists; tests must survive renamed IDs and shuffled tasks.
* Preview makes zero destination writes. Never retry a write blindly; reconcile from `applied_keys` + current state.
* A button never displays success as a placeholder; an unavailable connector returns an explicit state.
* No external email, ERP, payment or bank calls. Secrets only via environment variables.

## v2 verifier
* `register.import_register(journal, case, scenario)`, `register.requests(journal, case, batch)`. R1 lives in its own table and fixture file.
* `scan.compare(requests, snapshot)` is pure. `scan.run_scan(journal, sandbox, case, batch, trigger)` persists append-only scans and findings.
* `sandbox.read_snapshot(case)` reads one consistent snapshot from a new connection and returns `complete=False` on failure, never an empty success.
* FindingStatus `VERIFIED | MISSING | CONFLICT | UNKNOWN`. Cause status `EXPLAINED | PARTIAL | UNKNOWN`.
* Revisions are kept distinct: register revision (R1), alias revision (Services@n), case revision (case_rev) and destination revision (dest_meta).
