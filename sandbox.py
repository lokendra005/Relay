"""Simulated destination (dest.db): suppliers, orders, holds, notices, review tasks.

Independent from the Relay journal so a dropped acknowledgement can be reproduced.
Every mutation is keyed: the row change and its applied key + response commit in one
transaction. Repeating a key returns the stored response (replay) and never re-applies.
No external email, ERP, payment or bank integration exists here.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from typing import Any, Optional

from contracts import Conflict, NotFound, RelayError, canonical, digest

_EMSCRIPTEN = sys.platform == "emscripten"

SCHEMA = """
CREATE TABLE IF NOT EXISTS budgets (case_id TEXT PRIMARY KEY, opening_paise INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS suppliers (
  case_id TEXT, supplier_id TEXT, vendor_id TEXT, terms TEXT, purchase_approved INTEGER DEFAULT 0,
  version INTEGER, PRIMARY KEY (case_id, supplier_id), UNIQUE (case_id, vendor_id));
CREATE TABLE IF NOT EXISTS orders (
  case_id TEXT, po_id TEXT, vendor_id TEXT, supplier_id TEXT, amount_paise INTEGER, status TEXT,
  version INTEGER, PRIMARY KEY (case_id, po_id));
CREATE TABLE IF NOT EXISTS holds (
  case_id TEXT, hold_id TEXT, po_id TEXT, amount_paise INTEGER, purpose TEXT, status TEXT,
  version INTEGER, PRIMARY KEY (case_id, hold_id));
CREATE TABLE IF NOT EXISTS notices (
  case_id TEXT, notice_id TEXT, ref_po TEXT, status TEXT, version INTEGER, PRIMARY KEY (case_id, notice_id));
CREATE TABLE IF NOT EXISTS review_tasks (
  case_id TEXT, task_id TEXT, notice_id TEXT, incident_id TEXT, status TEXT, version INTEGER,
  PRIMARY KEY (case_id, task_id), UNIQUE (case_id, incident_id, notice_id));
CREATE TABLE IF NOT EXISTS applied_keys (
  op_key TEXT PRIMARY KEY, case_id TEXT, op TEXT, payload_digest TEXT, response TEXT, applied_at REAL);
CREATE TABLE IF NOT EXISTS faults (case_id TEXT, kind TEXT, op TEXT, PRIMARY KEY (case_id, kind, op));
CREATE TABLE IF NOT EXISTS dest_meta (case_id TEXT PRIMARY KEY, revision INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS write_log (seq INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, op TEXT, op_key TEXT, at REAL);
"""


class LostAck(RelayError):
    """The mutation committed but the acknowledgement never reached the caller."""
    status = 504
    code = "LOST_ACK"


class WriteFailed(RelayError):
    status = 502
    code = "WRITE_FAILED"


class Sandbox:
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

    # ------------------------------------------------------------------ setup
    def open_case(self, case_id: str, opening_paise: int) -> None:
        with self.connect() as c:
            c.execute("INSERT OR IGNORE INTO budgets VALUES (?,?)", (case_id, opening_paise))
            c.execute("INSERT OR IGNORE INTO dest_meta VALUES (?,0)", (case_id,))

    # ------------------------------------------------------------------ faults
    def set_fault(self, case_id: str, kind: str, op: str) -> None:
        with self.connect() as c:
            c.execute("INSERT OR REPLACE INTO faults VALUES (?,?,?)", (case_id, kind, op))

    def _take_fault(self, c: sqlite3.Connection, case_id: str, kind: str, op: str) -> bool:
        cur = c.execute("DELETE FROM faults WHERE case_id=? AND kind=? AND op=?", (case_id, kind, op))
        return cur.rowcount > 0

    # ------------------------------------------------------------------ keyed mutation
    def apply(self, case_id: str, op_key: str, op: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Apply one keyed mutation atomically. Returns the stored response.

        A repeated key with the same payload returns the original response with replay=True.
        A repeated key with a different payload raises CONFLICT.
        """
        pd = digest(payload)
        c = self.connect()
        lost = False
        try:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT * FROM applied_keys WHERE op_key=?", (op_key,)).fetchone()
            if row:
                c.execute("ROLLBACK")
                if row["payload_digest"] != pd:
                    raise Conflict("operation key reused with a different payload", code="CONFLICT",
                                   op_key=op_key)
                resp = json.loads(row["response"])
                resp["replay"] = True
                return resp
            if self._take_fault(c, case_id, "fail_before_write", op):
                c.execute("COMMIT")
                raise WriteFailed(f"injected failure before {op}")
            handler = getattr(self, f"_op_{op}", None)
            if handler is None:
                raise RelayError(f"unknown destination operation {op}")
            resp = handler(c, case_id, payload)
            resp.update({"op": op, "op_key": op_key, "replay": False})
            c.execute("INSERT INTO applied_keys VALUES (?,?,?,?,?,?)",
                      (op_key, case_id, op, pd, canonical(resp), time.time()))
            c.execute("INSERT INTO write_log (case_id, op, op_key, at) VALUES (?,?,?,?)",
                      (case_id, op, op_key, time.time()))
            self._bump(c, case_id)
            lost = self._take_fault(c, case_id, "lose_ack", op)
            c.execute("COMMIT")
        except Exception:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        finally:
            c.close()
        if lost:
            raise LostAck(f"acknowledgement lost after {op} committed", op_key=op_key)
        return resp

    def applied(self, op_key: str) -> Optional[dict[str, Any]]:
        with self.connect() as c:
            row = c.execute("SELECT * FROM applied_keys WHERE op_key=?", (op_key,)).fetchone()
        if not row:
            return None
        return {"payload_digest": row["payload_digest"], "response": json.loads(row["response"]), "op": row["op"]}

    @staticmethod
    def _bump(c, case_id: str) -> None:
        """Destination revision increments in the same transaction as every mutation."""
        c.execute("INSERT OR IGNORE INTO dest_meta VALUES (?,0)", (case_id,))
        c.execute("UPDATE dest_meta SET revision=revision+1 WHERE case_id=?", (case_id,))

    # ------------------------------------------------------------------ operations
    def _op_create_supplier(self, c, case_id, p):
        if c.execute("SELECT 1 FROM suppliers WHERE case_id=? AND vendor_id=?", (case_id, p["vendor_id"])).fetchone():
            raise Conflict("supplier already exists for vendor", vendor_id=p["vendor_id"])
        n = c.execute("SELECT COUNT(*) FROM suppliers WHERE case_id=?", (case_id,)).fetchone()[0] + 1
        sid = f"S{n}"
        # Onboarding never grants purchase approval.
        c.execute("INSERT INTO suppliers VALUES (?,?,?,?,0,1)", (case_id, sid, p["vendor_id"], p["terms"]))
        return {"resource": f"supplier:{sid}", "supplier_id": sid, "vendor_id": p["vendor_id"], "version": 1}

    def _op_create_order(self, c, case_id, p):
        if c.execute("SELECT 1 FROM orders WHERE case_id=? AND po_id=?", (case_id, p["po_id"])).fetchone():
            raise Conflict("order id already used", po_id=p["po_id"])
        c.execute("INSERT INTO orders VALUES (?,?,?,?,?,?,1)",
                  (case_id, p["po_id"], p["vendor_id"], p["supplier_id"], p["amount_paise"], "DRAFT"))
        return {"resource": f"order:{p['po_id']}", "po_id": p["po_id"], "status": "DRAFT", "version": 1}

    def _op_create_hold(self, c, case_id, p):
        avail = self._available(c, case_id)
        if p["amount_paise"] > avail:
            raise Conflict("insufficient budget", available=avail)
        c.execute("INSERT INTO holds VALUES (?,?,?,?,?,?,1)",
                  (case_id, p["hold_id"], p["po_id"], p["amount_paise"], p["purpose"], "ACTIVE"))
        return {"resource": f"hold:{p['hold_id']}", "hold_id": p["hold_id"], "status": "ACTIVE", "version": 1}

    def _op_send_notice(self, c, case_id, p):
        c.execute("INSERT INTO notices VALUES (?,?,?,?,1)", (case_id, p["notice_id"], p["ref_po"], "SENT"))
        return {"resource": f"notice:{p['notice_id']}", "status": "SENT", "version": 1}

    def _op_pause_order(self, c, case_id, p):
        o = c.execute("SELECT * FROM orders WHERE case_id=? AND po_id=?", (case_id, p["po_id"])).fetchone()
        if not o:
            raise NotFound("order missing", po_id=p["po_id"])
        if o["status"] != "DRAFT" or o["version"] != p["expected_version"] or o["vendor_id"] != p["expected_vendor"]:
            raise Conflict("order changed outside Relay", current={k: o[k] for k in o.keys()})
        c.execute("UPDATE orders SET status='PAUSED', version=version+1 WHERE case_id=? AND po_id=?",
                  (case_id, p["po_id"]))
        return {"resource": f"order:{p['po_id']}", "status": "PAUSED", "version": o["version"] + 1}

    def _op_release_hold(self, c, case_id, p):
        h = c.execute("SELECT * FROM holds WHERE case_id=? AND hold_id=?", (case_id, p["hold_id"])).fetchone()
        o = c.execute("SELECT * FROM orders WHERE case_id=? AND po_id=?", (case_id, p["po_id"])).fetchone()
        if not h or not o:
            raise NotFound("hold or order missing")
        if (h["status"] != "ACTIVE" or h["version"] != p["expected_version"] or h["po_id"] != p["po_id"]
                or h["amount_paise"] != p["amount_paise"] or o["status"] != "PAUSED"):
            raise Conflict("hold or order changed outside Relay",
                           hold={k: h[k] for k in h.keys()}, order={k: o[k] for k in o.keys()})
        c.execute("UPDATE holds SET status='RELEASED', version=version+1 WHERE case_id=? AND hold_id=?",
                  (case_id, p["hold_id"]))
        return {"resource": f"hold:{p['hold_id']}", "status": "RELEASED", "version": h["version"] + 1,
                "released_paise": h["amount_paise"]}

    def _op_create_review_task(self, c, case_id, p):
        n = c.execute("SELECT COUNT(*) FROM review_tasks WHERE case_id=?", (case_id,)).fetchone()[0] + 1
        tid = f"RT-{n}"
        c.execute("INSERT INTO review_tasks VALUES (?,?,?,?,?,1)",
                  (case_id, tid, p["notice_id"], p["incident_id"], "OPEN"))
        return {"resource": f"review:{tid}", "task_id": tid, "status": "OPEN", "version": 1}

    # ------------------------------------------------------------------ reads
    @staticmethod
    def _available(c, case_id) -> int:
        opening = c.execute("SELECT opening_paise FROM budgets WHERE case_id=?", (case_id,)).fetchone()
        active = c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM holds WHERE case_id=? AND status='ACTIVE'",
                           (case_id,)).fetchone()[0]
        return (opening[0] if opening else 0) - active

    def available(self, case_id: str) -> int:
        with self.connect() as c:
            return self._available(c, case_id)

    def read(self, case_id: str, resource: str) -> Optional[dict[str, Any]]:
        kind, rid = resource.split(":", 1)
        table, col = {"supplier": ("suppliers", "supplier_id"), "order": ("orders", "po_id"),
                      "hold": ("holds", "hold_id"), "notice": ("notices", "notice_id"),
                      "review": ("review_tasks", "task_id")}[kind]
        with self.connect() as c:
            row = c.execute(f"SELECT * FROM {table} WHERE case_id=? AND {col}=?", (case_id, rid)).fetchone()
        return dict(row) if row else None

    def supplier_for_vendor(self, case_id: str, vendor_id: str) -> Optional[dict[str, Any]]:
        with self.connect() as c:
            row = c.execute("SELECT * FROM suppliers WHERE case_id=? AND vendor_id=?", (case_id, vendor_id)).fetchone()
        return dict(row) if row else None

    def snapshot(self, case_id: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        with self.connect() as c:
            for table, key in (("suppliers", "supplier_id"), ("orders", "po_id"), ("holds", "hold_id"),
                               ("notices", "notice_id"), ("review_tasks", "task_id")):
                rows = c.execute(f"SELECT * FROM {table} WHERE case_id=? ORDER BY {key}", (case_id,)).fetchall()
                out[table] = [dict(r) for r in rows]
            out["available_paise"] = self._available(c, case_id)
            b = c.execute("SELECT opening_paise FROM budgets WHERE case_id=?", (case_id,)).fetchone()
            out["opening_paise"] = b[0] if b else 0
            out["writes"] = c.execute("SELECT COUNT(*) FROM write_log WHERE case_id=?", (case_id,)).fetchone()[0]
            r = c.execute("SELECT revision FROM dest_meta WHERE case_id=?", (case_id,)).fetchone()
            out["revision"] = r[0] if r else 0
            out["applied_keys"] = c.execute("SELECT COUNT(*) FROM applied_keys WHERE case_id=?", (case_id,)).fetchone()[0]
        return out

    # ------------------------------------------------------------------ outside edits (demo / tests)
    def external_edit(self, case_id: str, resource: str, status: Optional[str] = None,
                      amount_paise: Optional[int] = None) -> dict[str, Any]:
        """Simulate another system changing a record without Relay. Bumps the version."""
        kind, rid = resource.split(":", 1)
        table, col = {"order": ("orders", "po_id"), "hold": ("holds", "hold_id")}[kind]
        with self.connect() as c:
            self._bump(c, case_id)
            if status:
                c.execute(f"UPDATE {table} SET status=?, version=version+1 WHERE case_id=? AND {col}=?",
                          (status, case_id, rid))
            if amount_paise is not None:
                c.execute(f"UPDATE {table} SET amount_paise=?, version=version+1 WHERE case_id=? AND {col}=?",
                          (amount_paise, case_id, rid))
        return self.read(case_id, resource) or {}

    def insert_unrelated_supplier(self, case_id: str, vendor_id: str, terms: str = "net30") -> dict[str, Any]:
        """Test/demo helper: another system created a supplier Relay never asked for."""
        with self.connect() as c:
            n = c.execute("SELECT COUNT(*) FROM suppliers WHERE case_id=?", (case_id,)).fetchone()[0] + 1
            c.execute("INSERT INTO suppliers VALUES (?,?,?,?,0,1)", (case_id, f"S{n}", vendor_id, terms))
            self._bump(c, case_id)
        return self.supplier_for_vendor(case_id, vendor_id) or {}

    def read_snapshot(self, case_id: str) -> dict[str, Any]:
        """One consistent destination snapshot from a fresh connection. Never returns a fake empty listing:
        a failed or partial read comes back with complete=False and an error."""
        c = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        try:
            c.execute("BEGIN")   # single read transaction = single consistent snapshot
            faults = {r[0] for r in c.execute("SELECT kind FROM faults WHERE case_id=? AND op='read'", (case_id,))}
            rev_row = c.execute("SELECT revision FROM dest_meta WHERE case_id=?", (case_id,)).fetchone()
            if "read_timeout" in faults:
                return {"complete": False, "error": "TIMEOUT: destination read did not finish", "revision": None,
                        "suppliers": [], "orders": [], "holds": [], "notices": [], "review_tasks": []}
            out: dict[str, Any] = {"complete": True, "error": None, "revision": rev_row[0] if rev_row else 0}
            for t, k in (("suppliers", "supplier_id"), ("orders", "po_id"), ("holds", "hold_id"),
                         ("notices", "notice_id"), ("review_tasks", "task_id")):
                out[t] = [dict(r) for r in c.execute(f"SELECT * FROM {t} WHERE case_id=? ORDER BY {k}", (case_id,))]
            out["applied_keys"] = c.execute("SELECT COUNT(*) FROM applied_keys WHERE case_id=?", (case_id,)).fetchone()[0]
            if "read_incomplete" in faults:
                out["suppliers"] = out["suppliers"][:1]
                out.update(complete=False, error="INCOMPLETE: supplier page 2 of 2 was not returned")
            c.execute("COMMIT")
            return out
        except sqlite3.Error as e:
            return {"complete": False, "error": f"READ_ERROR: {e}", "revision": None,
                    "suppliers": [], "orders": [], "holds": [], "notices": [], "review_tasks": []}
        finally:
            c.close()

    def set_read_fault(self, case_id: str, kind: Optional[str]) -> None:
        with self.connect() as c:
            c.execute("DELETE FROM faults WHERE case_id=? AND op='read'", (case_id,))
            if kind:
                c.execute("INSERT INTO faults VALUES (?,?,?)", (case_id, f"read_{kind}", "read"))

    def key_count(self, case_id: str) -> tuple[int, int]:
        with self.connect() as c:
            n = c.execute("SELECT COUNT(*) FROM applied_keys WHERE case_id=?", (case_id,)).fetchone()[0]
            r = c.execute("SELECT revision FROM dest_meta WHERE case_id=?", (case_id,)).fetchone()
        return n, (r[0] if r else 0)
