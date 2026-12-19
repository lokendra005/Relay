import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from contracts import ApproveRequest, CorrectRequest, w1_scenario  # noqa: E402
from tools import Relay  # noqa: E402
from workers import run_scenario  # noqa: E402
import repair  # noqa: E402


class Oracle:
    """Independent test oracle: reads dest.db through its own connection, never Relay's flags."""

    def __init__(self, path: str):
        self.path = path

    def q(self, sql, *args):
        c = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        c.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in c.execute(sql, args)]
        finally:
            c.close()

    def rows(self, case_id):
        out = {}
        for t, k in (("suppliers", "supplier_id"), ("orders", "po_id"), ("holds", "hold_id"),
                     ("notices", "notice_id"), ("review_tasks", "task_id")):
            out[t] = self.q(f"SELECT * FROM {t} WHERE case_id=? ORDER BY {k}", case_id)
        out["writes"] = self.q("SELECT COUNT(*) n FROM write_log WHERE case_id=?", case_id)[0]["n"]
        opening = self.q("SELECT opening_paise FROM budgets WHERE case_id=?", case_id)[0]["opening_paise"]
        active = sum(h["amount_paise"] for h in out["holds"] if h["status"] == "ACTIVE")
        out["available"] = opening - active
        return out

    def one(self, case_id, table, col, val):
        r = self.q(f"SELECT * FROM {table} WHERE case_id=? AND {col}=?", case_id, val)
        return r[0] if r else None


@pytest.fixture
def env(tmp_path):
    relay = Relay(str(tmp_path / "relay.db"), str(tmp_path / "dest.db"))
    return relay, Oracle(str(tmp_path / "dest.db"))


def ran(relay, scenario=None, key="k1"):
    cid = relay.create_case(scenario or w1_scenario())
    run_scenario(relay, cid, key)
    return cid


def finding_for(relay, cid, request_id="G2"):
    import scan
    sc = scan.latest_scan(relay.journal, cid)
    return next(f for f in sc["findings"] if f["request_id"] == request_id)


def correct_services(relay, cid, rev=1, request_id="G2", alias="Services"):
    import register
    f = finding_for(relay, cid, request_id)
    row = next(r for r in register.requests(relay.journal, cid) if r["request_id"] == request_id)
    return repair.correct(relay, cid, CorrectRequest(finding_id=f["finding_id"], alias=alias, expected_alias_rev=rev,
                                                     new_vendor=row["vendor_id"], evidence_ref=row["source_ref"],
                                                     reason="register R1 shows a separate entity"))


def preview_approve(relay, cid, cor):
    pv = repair.preview(relay, cid, cor["correction_id"])
    repair.approve(relay, cid, pv["plan_id"], ApproveRequest(digest=pv["digest"], case_rev=pv["case_rev"],
                                                              reason="reviewed exact changes"))
    return pv
