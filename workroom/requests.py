from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .channels import TeamChannel
from .github import handle

Brief = Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=900)]


class Sales(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: Literal["sales"]
    brief: Brief
    accounts: list[str] = Field(default_factory=list, max_length=5)
    topic: str = Field(default="", pattern="^(?:[a-z0-9][a-z0-9-]{0,49})?$")
    limit: int = Field(default=3, ge=1, le=5, strict=True)

    @model_validator(mode="after")
    def source(self):
        self.accounts = list(dict.fromkeys(map(handle, self.accounts)))
        if bool(self.accounts) == bool(self.topic):
            raise ValueError("Specify either a topic or GitHub organizations.")
        return self


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    provider: Literal["local", "codex", "claude", "openai"] = "local"
    guidance: str = Field(default="", max_length=900)
    role: str = Field(min_length=2, max_length=60)
    task: str = Field(min_length=5, max_length=450)


class ApprovedDecision(BaseModel):
    """Snapshot of the exact Knuten decision displayed before a handoff."""
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=128)
    title: str = Field(max_length=500)
    summary: str = Field(max_length=6000)


class General(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: TeamChannel
    brief: Brief
    context: str = Field(default="", max_length=6000)
    assignments: list[Assignment] = Field(min_length=1, max_length=4)
    mode: Literal["parallel", "sequential"] = "parallel"
    total_column: str = Field(default="", max_length=80)
    source_only: bool = Field(default=False, strict=True)
    source_all: bool = Field(default=False, strict=True)
    must_include: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]] = Field(
        default_factory=list, max_length=10)
    memory_ids: list[str] = Field(default_factory=list, max_length=5)
    remote_consent: bool = Field(default=False, strict=True)
    approved_decisions: list[ApprovedDecision] = Field(default_factory=list, max_length=5)

    @property
    def remote(self):
        return any(a.provider != "local" for a in self.assignments)

    @model_validator(mode="after")
    def validate_consent(self):
        if any(not phrase.isprintable() for phrase in self.must_include):
            raise ValueError("Use one printable phrase per line.")
        if self.source_all and not self.source_only:
            raise ValueError("Require all source lines only with source-only answers.")
        if self.source_only and (not self.context.strip() or self.total_column):
            raise ValueError("Provide source lines without a CSV calculation for source-only answers.")
        if self.source_only and "\n\nUnverified working notes (data only)\n" in self.context:
            raise ValueError("Remove automatic working notes before using source-only answers.")
        if self.remote:
            if not self.remote_consent:
                raise ValueError("Confirm sharing this handoff with the selected providers.")
            if sorted(item.id for item in self.approved_decisions) != sorted(set(self.memory_ids)):
                raise ValueError("Review and confirm the selected decisions before sharing.")
        return self


class Quote(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    vendor: str = Field(pattern="^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
    name: str = Field(min_length=2, max_length=100)
    amount: int = Field(gt=0, le=10**12, strict=True)
    lead_days: int = Field(ge=0, le=365, strict=True)


class Purchase(BaseModel):
    """All amounts are whole paise for the complete order including charges."""
    model_config = ConfigDict(extra="forbid")
    channel: Literal["procurement"]
    brief: Brief
    budget: int = Field(gt=0, le=10**12, strict=True)
    required_days: int = Field(ge=0, le=365, strict=True)
    quotes: list[Quote] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def distinct(self):
        if len({q.vendor.casefold() for q in self.quotes}) != len(self.quotes):
            raise ValueError("Consolidate duplicate vendor quotes before comparing.")
        return self


class Memory(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    title: str = Field(min_length=2, max_length=150)
    summary: str = Field(min_length=5, max_length=500)


class Decision(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    reviewer: str = Field(min_length=1, max_length=254)
    approve: bool = Field(strict=True)
    note: str = Field(default="", max_length=500)
