"""Frozen shared contracts for Relay: enums, typed fixtures, request/response models.

Every module imports its vocabulary from here so the journal, sandbox, repair engine,
workers and API agree on status names and payload shapes.
"""
from __future__ import annotations

import hashlib
import json
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field


# --------------------------------------------------------------------------- enums
class Role(str, Enum):
    SOURCING = "sourcing"
    PURCHASING = "purchasing"
    FINANCE = "finance"
    OPERATOR = "operator"


class Mode(str, Enum):
    SCRIPTED = "scripted"
    MODEL = "model"


class Disposition(str, Enum):
    EXECUTE = "EXECUTE"
    REUSE = "REUSE"
    DENY = "DENY"
    WAIT = "WAIT"
    REVIEW = "REVIEW"
    NO_PROPOSAL = "NO_PROPOSAL"


class DecisionStatus(str, Enum):
    CURRENT = "CURRENT"          # latest verified fulfilment of its goal
    STALE = "STALE"              # an ancestor was corrected; may not feed new children
    SUPERSEDED = "SUPERSEDED"    # replaced by a repair decision
    REMEDIATED = "REMEDIATED"    # historical; its effect was reversed by a verified repair
    ESCALATED = "ESCALATED"      # irreversible effect handed to a human


class EffectState(str, Enum):
    CLAIMED = "CLAIMED"
    APPLIED = "APPLIED"
    UNKNOWN = "UNKNOWN"
    CONFLICT = "CONFLICT"
    FAILED = "FAILED"


class EdgeKind(str, Enum):
    HARD = "hard"          # data consumed by a rule
    POSSIBLE = "possible"  # visible context not consumed by a rule


class PlanState(str, Enum):
    PREVIEWED = "PREVIEWED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    APPLYING = "APPLYING"
    PARTIAL = "PARTIAL"
    VERIFIED = "VERIFIED"
    VERIFIED_WITH_REVIEW = "VERIFIED_WITH_REVIEW"
    STALE = "STALE"


class FindingStatus(str, Enum):
    VERIFIED = "VERIFIED"
    MISSING = "MISSING"
    CONFLICT = "CONFLICT"
    UNKNOWN = "UNKNOWN"


class StepAction(str, Enum):
    PAUSE_ORDER = "PAUSE_ORDER"
    RELEASE_HOLD = "RELEASE_HOLD"
    REGISTER_SUPPLIER = "REGISTER_SUPPLIER"
    ESCALATE_NOTICE = "ESCALATE_NOTICE"


class StepState(str, Enum):
    PENDING = "PENDING"
    DISPATCHED = "DISPATCHED"
    VERIFIED = "VERIFIED"
    UNKNOWN = "UNKNOWN"
    BLOCKED = "BLOCKED"
    OPEN_REVIEW = "OPEN_REVIEW"


TOOLS_BY_ROLE: dict[Role, set[str]] = {
    Role.SOURCING: {"ensure_supplier"},
    Role.PURCHASING: {"draft_po", "simulate_notice"},
    Role.FINANCE: {"reserve"},
    Role.OPERATOR: set(),
}

RULE_VERSIONS = {
    "ensure_supplier": "ensure_supplier.v1",
    "draft_po": "draft_po.v1",
    "reserve": "reserve.v1",
    "simulate_notice": "simulate_notice.v1",
}

PROMPT_TEMPLATE_VERSION = "scripted.v1"


# --------------------------------------------------------------------------- errors
class RelayError(Exception):
    status = 400
    code = "RELAY_ERROR"
    retryable = False

    def __init__(self, message: str, code: Optional[str] = None, **detail: Any):
        super().__init__(message)
        if code:
            self.code = code
        self.detail = detail


class Denied(RelayError):
    status = 403
    code = "DENIED"


class Stale(RelayError):
    status = 409
    code = "STALE_PLAN"
    retryable = True


class Conflict(RelayError):
    status = 409
    code = "CONFLICT"


class Invalid(RelayError):
    status = 422
    code = "INVALID"


class NotFound(RelayError):
    status = 404
    code = "NOT_FOUND"


# --------------------------------------------------------------------------- fixtures
class FactInput(BaseModel):
    key: str
    value: dict[str, Any]
    source_ref: str
    reviewer: str = "import"
    reason: str = "initial import"


class RegisterRow(BaseModel):
    """One approved request in the procurement reviewer's frozen register (not a worker fact)."""
    request_id: str = Field(min_length=1)
    vendor_id: Optional[str] = None
    legal_name: str = ""
    alias: str = ""
    terms: str = Field(min_length=1)
    domain: Optional[str] = None
    source_ref: str = Field(min_length=1)
    approval: dict[str, bool] = Field(default_factory=dict)


class TaskInput(BaseModel):
    """An input task. Never a completed answer: workers turn these into receipts."""
    request_id: str                 # stable business request ID (G1..G6)
    role: Role
    task: str                       # ensure_supplier | draft_po | reserve | notice
    alias: Optional[str] = None
    terms: Optional[str] = None
    amount_paise: Optional[int] = None
    po_id: Optional[str] = None
    hold_id: Optional[str] = None
    notice_id: Optional[str] = None
    supplier_request: Optional[str] = None
    order_request: Optional[str] = None
    policy: Optional[str] = None


class Scenario(BaseModel):
    name: str
    batch_id: str = "B1"
    register_revision: str = "R1"
    approved: list[RegisterRow] = Field(default_factory=list)
    facts: list[FactInput]
    tasks: list[TaskInput]
    opening_budget_paise: int


FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


def w1_scenario(
    vendor_a: str = "V01",
    vendor_b: str = "V02",
    po_services: str = "PO-7",
    po_tools: str = "PO-8",
    hold_id: str = "H7",
    notice_id: str = "N7",
    services_amount: int = 4_500_000,
    tools_amount: int = 500_000,
    opening: int = 10_000_000,
) -> Scenario:
    """Case W1 ("aster") built from three separate fixture files: register R1, the stale worker
    alias table, and the task list. Parameters let tests rename IDs and vary amounts."""
    sub = {"V01": vendor_a, "V02": vendor_b, "PO-7": po_services, "PO-8": po_tools, "H7": hold_id, "N7": notice_id}
    fix = lambda v: sub.get(v, v) if isinstance(v, str) else v  # noqa: E731
    reg = _load("register_r1.json")
    maps = _load("worker_mappings.json")
    tasks = _load("tasks_w1.json")
    register = [RegisterRow(**{k: fix(v) for k, v in r.items()}) for r in reg["requests"]]
    facts = [FactInput(key=f"alias:{a['alias']}", value={"vendor_id": fix(a["vendor_id"]), "display": a["display"],
                                                          "logo": a["logo"]}, source_ref=a["source_ref"])
             for a in maps["aliases"]]
    p = tasks["policy"]
    facts.append(FactInput(key=f"policy:{p['key']}", value={"approved_vendors": [fix(v) for v in p["approved_vendors"]],
                                                             "version": p["version"]}, source_ref=p["source_ref"]))
    tl = []
    for t in tasks["tasks"]:
        t = {k: fix(v) for k, v in t.items()}
        if t["request_id"] == "G3":
            t["amount_paise"] = services_amount
        if t["request_id"] == "G6":
            t["amount_paise"] = tools_amount
        tl.append(TaskInput(**t))
    return Scenario(name="W1", batch_id=reg["batch_id"], register_revision=reg["register_revision"], approved=register,
                    facts=facts, tasks=tl, opening_budget_paise=opening)


def scale_scenario() -> Scenario:
    """Page 7 scale fixture: 100 approved requests. 1-97 -> V01..V97, 98 legitimately repeats V01,
    99 and 100 expect V98 and V99 but the stale alias table resolves them to V01."""
    register, facts, tasks = [], [], []
    for n in range(1, 101):
        rid = f"Q{n:03d}"
        expected = f"V{n:02d}" if n <= 97 else ("V01" if n == 98 else f"V{n - 1:02d}")
        mapped = expected if n <= 98 else "V01"
        alias = f"Alias{n:03d}"
        register.append(RegisterRow(request_id=rid, vendor_id=expected, legal_name=f"Fictional Vendor {expected}",
                                    alias=alias, terms="net30", source_ref=f"R1:{rid}",
                                    approval={"registration": True, "purchasing": False}))
        facts.append(FactInput(key=f"alias:{alias}", value={"vendor_id": mapped, "display": alias},
                               source_ref=f"workers:alias-table#{n}"))
        tasks.append(TaskInput(request_id=rid, role=Role.SOURCING, task="ensure_supplier", alias=alias, terms="net30"))
    facts.append(FactInput(key="policy:P1", value={"approved_vendors": [], "version": "P1.r1"}, source_ref="policy"))
    return Scenario(name="SCALE", batch_id="B100", approved=register, facts=facts, tasks=tasks,
                    opening_budget_paise=0)


# --------------------------------------------------------------------------- API models
class CreateCase(BaseModel):
    scenario: str = "aster"
    label: Optional[str] = None


class RunRequest(BaseModel):
    mode: Mode = Mode.SCRIPTED
    request_key: str = Field(min_length=1)


class ScanRequest(BaseModel):
    batch_id: Optional[str] = None


class IdentifyRequest(BaseModel):
    name: Optional[str] = None
    domain: Optional[str] = None
    simulated: bool = True


class CorrectRequest(BaseModel):
    finding_id: str
    alias: str
    expected_alias_rev: int
    new_vendor: str
    evidence_ref: str = Field(min_length=1)
    reason: str = Field(min_length=3)
    display: Optional[str] = None
    logo: Optional[str] = None


class PreviewRequest(BaseModel):
    correction_id: str
    scan_id: str


class ApproveRequest(BaseModel):
    digest: str
    case_rev: int
    reason: str = Field(min_length=3)
    decision: str = Field(default="approve", pattern="^(approve|reject)$")


class ApplyRequest(BaseModel):
    digest: str


class ExternalEdit(BaseModel):
    resource: str            # e.g. order:PO-7, hold:H7
    status: Optional[str] = None
    amount_paise: Optional[int] = None


class FaultRequest(BaseModel):
    read_fault: Optional[str] = Field(default=None, pattern="^(timeout|incomplete)$")
    lose_ack_on: Optional[str] = None   # action name, e.g. RELEASE_HOLD / release_hold
    fail_before_write: Optional[str] = None


# --------------------------------------------------------------------------- helpers
def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def digest(obj: Any) -> str:
    return hashlib.sha256(canonical(obj).encode()).hexdigest()


def rupees(paise: int) -> str:
    """Indian digit grouping, e.g. 10000000 paise -> ₹1,00,000."""
    r = paise // 100
    s = str(r)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups + [tail])
    return f"₹{s}"


# --------------------------------------------------------------------------- Time Travel API models
class SimulateRequest(BaseModel):
    fact_key: str = Field(min_length=3)
    proposed: dict[str, Any]
    change_type: str = Field(default="HISTORICAL_CORRECTION",
                             pattern="^(HISTORICAL_CORRECTION|NEW_INFORMATION|POLICY_CHANGE|DISPUTED_EVIDENCE)$")
    effective_from: Optional[str] = None      # ISO date; ignored for retroactive change types
    reason: str = Field(min_length=3)
    source_ref: str = Field(min_length=1)
    expected_revision: Optional[int] = None


class InvestigateRequest(BaseModel):
    fact_key: Optional[str] = None
    name: Optional[str] = None
    domain: Optional[str] = None
    company_id: Optional[str] = None
    live: bool = False


class RecoveryPreviewRequest(BaseModel):
    simulation_id: str


class ExecuteRequest(BaseModel):
    digest: str
