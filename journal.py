"""Relay journal (relay.db): versioned facts, goals, runs, handles, decisions, edges,
effects, attempts, corrections, plans and steps. The dependency graph lives in SQL."""
from __future__ import annotations

import json
import sqlite3
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator, Optional

from contracts import Conflict, NotFound, canonical

_EMSCRIPTEN = sys.platform == "emscripten"

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (case_id TEXT PRIMARY KEY, scenario TEXT, label TEXT, revision INTEGER,
  created_at REAL, opening_paise INTEGER, inputs TEXT);
CREATE TABLE IF NOT EXISTS facts (case_id TEXT, fact_key TEXT, revision INTEGER, value TEXT, source_ref TEXT,
  reviewer TEXT, reason TEXT, observed_at REAL, superseded INTEGER DEFAULT 0,
  PRIMARY KEY (case_id, fact_key, revision));
CREATE TABLE IF NOT EXISTS heads (case_id TEXT, fact_key TEXT, revision INTEGER, PRIMARY KEY (case_id, fact_key));
CREATE TABLE IF NOT EXISTS goals (goal_id TEXT PRIMARY KEY, case_id TEXT, actor TEXT, task TEXT, alias TEXT,
  terms TEXT, amount_paise INTEGER, request_id TEXT, payload TEXT, status TEXT, created_at REAL,
  UNIQUE (case_id, request_id));
CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, case_id TEXT, goal_id TEXT, parent_run TEXT, role TEXT,
  mode TEXT, model TEXT, prompt_version TEXT, started_at REAL, ended_at REAL, status TEXT, proposals INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS handles (handle_id TEXT PRIMARY KEY, case_id TEXT, run_id TEXT, goal_id TEXT,
  node TEXT, node_revision INTEGER, node_kind TEXT, value TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS decisions (decision_id TEXT PRIMARY KEY, seq INTEGER, case_id TEXT, goal_id TEXT,
  run_id TEXT, attempt_id TEXT, tool_call_id TEXT, role TEXT, verb TEXT, args TEXT, inputs TEXT,
  rule_version TEXT, policy_version TEXT, disposition TEXT, reason TEXT, effect_id TEXT, prior_effect_id TEXT,
  outcome TEXT, status TEXT, superseded_by TEXT, mode TEXT, prompt_version TEXT, evidence TEXT,
  repair_step TEXT, created_at REAL);
CREATE INDEX IF NOT EXISTS decisions_goal ON decisions (case_id, goal_id);
CREATE TABLE IF NOT EXISTS edges (edge_id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, src TEXT,
  src_revision INTEGER, dst TEXT, kind TEXT, field_path TEXT);
CREATE INDEX IF NOT EXISTS edges_out ON edges (case_id, src, src_revision);
CREATE INDEX IF NOT EXISTS edges_in ON edges (case_id, dst);
CREATE TABLE IF NOT EXISTS effects (effect_id TEXT PRIMARY KEY, case_id TEXT, operation_key TEXT, op TEXT,
  payload TEXT, payload_digest TEXT, claim_state TEXT, external_ref TEXT, observed TEXT, observed_version INTEGER,
  decision_id TEXT, seq INTEGER, UNIQUE (case_id, operation_key));
CREATE TABLE IF NOT EXISTS attempts (attempt_id TEXT PRIMARY KEY, case_id TEXT, effect_id TEXT, decision_id TEXT,
  tool_call_id TEXT, outcome TEXT, response TEXT, at REAL);
CREATE TABLE IF NOT EXISTS corrections (correction_id TEXT PRIMARY KEY, case_id TEXT, fact_key TEXT,
  from_revision INTEGER, to_revision INTEGER, reviewer TEXT, reason TEXT, evidence_ref TEXT, at REAL,
  changed_fields TEXT, affected TEXT, finding_id TEXT, scan_id TEXT);
CREATE TABLE IF NOT EXISTS plans (plan_id TEXT PRIMARY KEY, case_id TEXT, correction_id TEXT, revision INTEGER,
  digest TEXT, snapshot TEXT, state TEXT, approved_by TEXT, approval_reason TEXT, approved_digest TEXT,
  created_at REAL, approved_at REAL, report TEXT, preview_ms REAL, apply_count INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS steps (step_id TEXT PRIMARY KEY, plan_id TEXT, ord INTEGER, action TEXT, resource TEXT,
  expected_version INTEGER, preconditions TEXT, desired TEXT, action_key TEXT, state TEXT, verification TEXT,
  decision_id TEXT);
CREATE TABLE IF NOT EXISTS incidents (incident_id TEXT PRIMARY KEY, case_id TEXT, correction_id TEXT, status TEXT,
  opened_at REAL);
CREATE TABLE IF NOT EXISTS run_requests (case_id TEXT, request_key TEXT, result TEXT, PRIMARY KEY (case_id, request_key));
CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, kind TEXT, payload TEXT, at REAL);
CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER);
"""

_case_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()


def case_lock(case_id: str) -> threading.RLock:
    with _locks_guard:
        return _case_locks.setdefault(case_id, threading.RLock())


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def loads(s: Optional[str]) -> Any:
    return json.loads(s) if s else None


class Journal:
    def __init__(self, path: str):
        self.path = path
        with self.connect() as c:
            c.executescript(SCHEMA)

    def connect(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        if not _EMSCRIPTEN:
            c.execute("PRAGMA journal_mode=WAL")
        return c

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Short BEGIN IMMEDIATE write transaction."""
        c = self.connect()
        try:
            c.execute("BEGIN IMMEDIATE")
            yield c
            c.execute("COMMIT")
        except Exception:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        finally:
            c.close()

    def next_seq(self, c: sqlite3.Connection, name: str) -> int:
        c.execute("INSERT OR IGNORE INTO counters VALUES (?,0)", (name,))
        c.execute("UPDATE counters SET value=value+1 WHERE name=?", (name,))
        return c.execute("SELECT value FROM counters WHERE name=?", (name,)).fetchone()[0]

    def event(self, c: sqlite3.Connection, case_id: str, kind: str, payload: dict[str, Any]) -> None:
        c.execute("INSERT INTO events (case_id, kind, payload, at) VALUES (?,?,?,?)",
                  (case_id, kind, canonical(payload), time.time()))

    # ------------------------------------------------------------------ cases & facts
    def create_case(self, case_id: str, scenario: str, label: str, opening_paise: int, inputs: Any) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO cases VALUES (?,?,?,?,?,?,?)",
                      (case_id, scenario, label, 1, time.time(), opening_paise, canonical(inputs)))
            self.event(c, case_id, "case_created", {"scenario": scenario})

    def case(self, case_id: str) -> dict[str, Any]:
        with self.connect() as c:
            row = c.execute("SELECT * FROM cases WHERE case_id=?", (case_id,)).fetchone()
        if not row:
            raise NotFound(f"unknown case {case_id}")
        return dict(row) | {"inputs": loads(row["inputs"])}

    def cases(self) -> list[dict[str, Any]]:
        with self.connect() as c:
            return [dict(r) | {"inputs": None} for r in c.execute("SELECT * FROM cases ORDER BY created_at DESC")]

    def append_fact(self, c: sqlite3.Connection, case_id: str, key: str, value: dict[str, Any], source_ref: str,
                    reviewer: str, reason: str, expected_revision: Optional[int] = None) -> int:
        head = c.execute("SELECT revision FROM heads WHERE case_id=? AND fact_key=?", (case_id, key)).fetchone()
        current = head[0] if head else 0
        if expected_revision is not None and expected_revision != current:
            raise Conflict("fact was edited by someone else; reload", code="STALE_REVISION",
                           current_revision=current)
        rev = current + 1
        c.execute("INSERT INTO facts VALUES (?,?,?,?,?,?,?,?,0)",
                  (case_id, key, rev, canonical(value), source_ref, reviewer, reason, time.time()))
        if head:
            c.execute("UPDATE facts SET superseded=1 WHERE case_id=? AND fact_key=? AND revision=?", (case_id, key, current))
        c.execute("INSERT OR REPLACE INTO heads VALUES (?,?,?)", (case_id, key, rev))
        return rev

    def fact(self, case_id: str, key: str, revision: Optional[int] = None) -> Optional[dict[str, Any]]:
        with self.connect() as c:
            if revision is None:
                h = c.execute("SELECT revision FROM heads WHERE case_id=? AND fact_key=?", (case_id, key)).fetchone()
                if not h:
                    return None
                revision = h[0]
            row = c.execute("SELECT * FROM facts WHERE case_id=? AND fact_key=? AND revision=?",
                            (case_id, key, revision)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["value"] = loads(d["value"])
        return d

    def facts(self, case_id: str) -> list[dict[str, Any]]:
        with self.connect() as c:
            rows = c.execute("SELECT * FROM facts WHERE case_id=? ORDER BY fact_key, revision", (case_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["value"] = loads(d["value"])
            out.append(d)
        return out

    def heads(self, case_id: str) -> dict[str, int]:
        with self.connect() as c:
            return {r["fact_key"]: r["revision"] for r in c.execute("SELECT * FROM heads WHERE case_id=?", (case_id,))}

    # ------------------------------------------------------------------ reads used across modules
    def decision(self, decision_id: str) -> dict[str, Any]:
        with self.connect() as c:
            row = c.execute("SELECT * FROM decisions WHERE decision_id=?", (decision_id,)).fetchone()
        if not row:
            raise NotFound(f"unknown decision {decision_id}")
        return self._dec(row)

    @staticmethod
    def _dec(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        for k in ("args", "inputs", "outcome", "evidence"):
            d[k] = loads(d[k])
        return d

    def decisions(self, case_id: str) -> list[dict[str, Any]]:
        with self.connect() as c:
            rows = c.execute("SELECT * FROM decisions WHERE case_id=? ORDER BY seq", (case_id,)).fetchall()
        return [self._dec(r) for r in rows]

    def edges(self, case_id: str) -> list[dict[str, Any]]:
        with self.connect() as c:
            return [dict(r) for r in c.execute("SELECT * FROM edges WHERE case_id=? ORDER BY edge_id", (case_id,))]

    def goals(self, case_id: str) -> list[dict[str, Any]]:
        with self.connect() as c:
            rows = c.execute("SELECT * FROM goals WHERE case_id=? ORDER BY created_at", (case_id,)).fetchall()
        return [dict(r) | {"payload": loads(r["payload"])} for r in rows]

    def goal_by_request(self, case_id: str, request_id: str) -> Optional[dict[str, Any]]:
        with self.connect() as c:
            row = c.execute("SELECT * FROM goals WHERE case_id=? AND request_id=?", (case_id, request_id)).fetchone()
        return dict(row) | {"payload": loads(row["payload"])} if row else None

    def effects(self, case_id: str) -> list[dict[str, Any]]:
        with self.connect() as c:
            rows = c.execute("SELECT * FROM effects WHERE case_id=? ORDER BY seq", (case_id,)).fetchall()
        return [dict(r) | {"payload": loads(r["payload"]), "observed": loads(r["observed"])} for r in rows]

    def effect(self, effect_id: str) -> Optional[dict[str, Any]]:
        with self.connect() as c:
            r = c.execute("SELECT * FROM effects WHERE effect_id=?", (effect_id,)).fetchone()
        return dict(r) | {"payload": loads(r["payload"]), "observed": loads(r["observed"])} if r else None

    def attempts(self, case_id: str) -> list[dict[str, Any]]:
        with self.connect() as c:
            rows = c.execute("SELECT * FROM attempts WHERE case_id=? ORDER BY at", (case_id,)).fetchall()
        return [dict(r) | {"response": loads(r["response"])} for r in rows]

    def runs(self, case_id: str) -> list[dict[str, Any]]:
        with self.connect() as c:
            return [dict(r) for r in c.execute("SELECT * FROM runs WHERE case_id=? ORDER BY started_at", (case_id,))]

    def events(self, case_id: str) -> list[dict[str, Any]]:
        with self.connect() as c:
            rows = c.execute("SELECT * FROM events WHERE case_id=? ORDER BY seq", (case_id,)).fetchall()
        return [dict(r) | {"payload": loads(r["payload"])} for r in rows]

    def corrections(self, case_id: str) -> list[dict[str, Any]]:
        with self.connect() as c:
            rows = c.execute("SELECT * FROM corrections WHERE case_id=? ORDER BY at", (case_id,)).fetchall()
        return [dict(r) | {"affected": loads(r["affected"]), "changed_fields": loads(r["changed_fields"])} for r in rows]

    def plans(self, case_id: str) -> list[dict[str, Any]]:
        with self.connect() as c:
            rows = c.execute("SELECT * FROM plans WHERE case_id=? ORDER BY created_at", (case_id,)).fetchall()
        return [self._plan(r) for r in rows]

    @staticmethod
    def _plan(r: sqlite3.Row) -> dict[str, Any]:
        return dict(r) | {"snapshot": loads(r["snapshot"]), "report": loads(r["report"])}

    def plan(self, plan_id: str) -> dict[str, Any]:
        with self.connect() as c:
            r = c.execute("SELECT * FROM plans WHERE plan_id=?", (plan_id,)).fetchone()
        if not r:
            raise NotFound(f"unknown plan {plan_id}")
        return self._plan(r)

    def steps(self, plan_id: str) -> list[dict[str, Any]]:
        with self.connect() as c:
            rows = c.execute("SELECT * FROM steps WHERE plan_id=? ORDER BY ord", (plan_id,)).fetchall()
        return [dict(r) | {"preconditions": loads(r["preconditions"]), "desired": loads(r["desired"]),
                           "verification": loads(r["verification"])} for r in rows]

    def incidents(self, case_id: str) -> list[dict[str, Any]]:
        with self.connect() as c:
            return [dict(r) for r in c.execute("SELECT * FROM incidents WHERE case_id=? ORDER BY opened_at", (case_id,))]
