from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .github import handle

Brief = Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=900)]


class Sales(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: Literal["sales"]
    brief: Brief
    accounts: list[str] = Field(default_factory=list, max_length=5)
    topic: str = Field(default="", pattern="^[a-z0-9][a-z0-9-]{0,49}$")
    limit: int = Field(default=3, ge=1, le=5, strict=True)

    @model_validator(mode="after")
    def source(self):
        self.accounts = list(dict.fromkeys(map(handle, self.accounts)))
        if bool(self.accounts) == bool(self.topic):
            raise ValueError("Specify either a topic or GitHub organizations.")
        return self
