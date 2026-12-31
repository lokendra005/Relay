"""Plan specialist roles locally. Only a user-submitted team can start work."""
from pydantic import BaseModel, Field

from .model import generate
from .requests import Assignment, Brief


class Goal(BaseModel):
    brief: Brief


class Plan(BaseModel):
    assignments: list[Assignment] = Field(min_length=1, max_length=4)


def plan(settings, goal):
    schema = Plan.model_json_schema()
    schema["properties"]["assignments"]["items"] = schema.pop("$defs")["Assignment"]
    raw = generate(settings, "Design a small team for the supplied goal. Return JSON with assignments: "
                   "two or three distinct specialist roles, with one concrete parallel task each. "
                   "Use short professional role names. They can reason over provided information, "
                   "analyze data and write outputs. They cannot call other services or take real-world "
                   "actions. Do not assign a manager or final editor. Write in the user's language.",
                   goal.model_dump(), 420, schema=schema)
    return Plan.model_validate_json(raw)
