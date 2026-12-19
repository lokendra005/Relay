"""Frozen approved register (R1). Owned by the procurement reviewer, stored apart from worker facts.

Workers never read or write it. Corrections never change it. It is the yardstick the scan uses.
"""
from __future__ import annotations

import time
from typing import Any

from contracts import Invalid, Scenario, canonical
from journal import Journal, loads

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (case_id TEXT, batch_id TEXT, request_id TEXT, register_revision TEXT,
  vendor_id TEXT, legal_name TEXT, alias TEXT, terms TEXT, domain TEXT, source_ref TEXT, approval TEXT,
  imported_at REAL, PRIMARY KEY (case_id, batch_id, request_id));
"""


def ensure_schema(j: Journal) -> None:
    with j.connect() as c:
        c.executescript(SCHEMA)


def import_register(j: Journal, case_id: str, sc: Scenario) -> int:
    ensure_schema(j)
    seen = set()
    for r in sc.approved:
        if r.request_id in seen:
            raise Invalid(f"duplicate request id {r.request_id} in register", code="DUPLICATE_REQUEST")
        seen.add(r.request_id)
        if not r.terms or not r.source_ref:
            raise Invalid(f"request {r.request_id} is missing required fields", code="MISSING_FIELD")
    with j.tx() as c:
        for r in sc.approved:
            c.execute("INSERT INTO requests VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (case_id, sc.batch_id, r.request_id, sc.register_revision, r.vendor_id, r.legal_name, r.alias,
                       r.terms, r.domain, r.source_ref, canonical(r.approval), time.time()))
    return len(sc.approved)


def requests(j: Journal, case_id: str, batch_id: str | None = None) -> list[dict[str, Any]]:
    ensure_schema(j)
    with j.connect() as c:
        if batch_id:
            rows = c.execute("SELECT * FROM requests WHERE case_id=? AND batch_id=? ORDER BY request_id",
                             (case_id, batch_id)).fetchall()
        else:
            rows = c.execute("SELECT * FROM requests WHERE case_id=? ORDER BY request_id", (case_id,)).fetchall()
    return [dict(r) | {"approval": loads(r["approval"])} for r in rows]


def batch_of(j: Journal, case_id: str) -> tuple[str, str]:
    rs = requests(j, case_id)
    if not rs:
        raise Invalid("case has no imported register", code="NO_REGISTER")
    return rs[0]["batch_id"], rs[0]["register_revision"]
