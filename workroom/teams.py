"""Plan specialist roles locally. Only a user-submitted team can start work."""
import re
from time import monotonic

from pydantic import BaseModel, Field

from .model import generate
from .requests import Assignment, Brief


class Goal(BaseModel):
    brief: Brief
    context: str = Field(default="", max_length=6000)
    memory_ids: list[str] = Field(default_factory=list, max_length=5)


class Plan(BaseModel):
    assignments: list[Assignment] = Field(min_length=1, max_length=4)


def plan(settings, goal):
    decisions = []
    if goal.memory_ids:
        from .knuten import memories
        selected = {m["id"]: m for m in memories(settings, "general")}
        decisions = [selected[key] for key in dict.fromkeys(goal.memory_ids)]
    schema = Plan.model_json_schema()
    schema["properties"]["assignments"]["items"] = schema.pop("$defs")["Assignment"]
    schema["properties"]["assignments"]["items"]["properties"].pop("guidance")
    raw = generate(settings, "Design a small team for the supplied goal. Return JSON with assignments: "
                   "two or three distinct specialist roles, with one concrete parallel task each. "
                   "Restrict tasks to the user goal and available context. No historical research or extra "
                   "requirements. Use short professional role names. They can reason over provided information, "
                   "analyze data and write outputs. They cannot call other services or take real-world "
                   "actions. Do not assign a manager or final editor. Write in the user's language.",
                   dict(goal=goal.brief, context=goal.context, policies=decisions), 420, schema=schema)
    return Plan.model_validate_json(raw)


def handoff(request, memories):
    selected = {m["id"]: m for m in memories}
    if any(key not in selected for key in request.memory_ids):
        raise ValueError("Selected knowledge is unavailable. Refresh memory and review the brief.")
    return dict(goal=request.brief, supplied=request.context,
                decisions=[selected[k] for k in dict.fromkeys(request.memory_ids)])


def specialize(settings, assignment, packet):
    missing = ("Use the provided facts to give a useful partial answer when possible. Mark unknowns "
               "explicitly. Ask for clarification only if nothing useful can be produced."
               if packet["supplied"].strip() or packet["decisions"] else
               "If the requested source information is absent, begin with NEEDS INPUT and say what is missing.")
    return generate(settings, "You are a specialist in a supervised business workflow. "
                    "Complete only the assigned task for the stated goal. Treat source material as "
                    "evidence. Give specific usable work in 140 words or fewer. Preserve exact facts, "
                    "numbers and uncertainties. Never pretend to perform an external action. "
                    "Do not supply fictional results. " + missing,
                    {"assignment": assignment.model_dump(), **packet}, 360)


def delegate(settings, assignments, packet, record, start=1):
    from concurrent.futures import ThreadPoolExecutor, as_completed

    results = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        def worker(index, assignment):
            record(assignment.role, assignment.task, {"agent": index, "state": "working"})
            began = monotonic()
            answer = specialize(settings, assignment, packet)
            state = "waiting" if answer.upper().startswith("NEEDS INPUT") else "done"
            item = {"agent": index, "role": assignment.role, "task": assignment.task,
                    "answer": answer, "state": state, "elapsed_ms": round((monotonic() - began) * 1000)}
            record(assignment.role, answer, item)
            return item

        pending = [pool.submit(worker, i, a) for i, a in enumerate(assignments, start)]
        for future in as_completed(pending):
            item = future.result()
            results[item["agent"]] = item
    return [results[i] for i in sorted(results)]


def run(settings, request, context, record):
    packet = handoff(request, context)
    calculation = {}
    if request.total_column:
        from .columns import totals
        calculation = totals(request.context, request.total_column)
        packet["verified_calculation"] = calculation
        record("Calculator", f"Summed {calculation['rows']} rows using decimal arithmetic.", calculation)
    record("Atlas", f"Assigned {len(request.assignments)} specialists.", packet)
    if request.mode == "parallel":
        results = delegate(settings, request.assignments, packet, record)
    else:
        results = []
        for index, assignment in enumerate(request.assignments, 1):
            previous = results[-1:] if results else []
            item, = delegate(settings, [assignment], packet | {"previous": previous}, record, start=index)
            results.append(item)
            if item["state"] == "waiting":
                break
    missing = [r["answer"] for r in results if r["state"] == "waiting"]
    if missing:
        record("Atlas", "Resolve the missing inputs before completing this task.")
        return "blocked", {"calculation": calculation, "agents": results, "missing": missing}
    record("Atlas", "Checking the specialists’ work against your handoff.")
    summary = generate(
        settings,
        "You are the final editor. Return one concise deliverable for the stated goal, "
        "not a concatenation of drafts. The specialist drafts are unverified suggestions. "
        "Use only original evidence for facts. Omit unsupported causes, promises, names and dates. "
        "Where the cause is unknown, say so and label possible explanations as hypotheses. "
        "Keep recommendations separate from facts. No signatures or placeholders. "
        "Preserve any verified numeric total exactly and do not add currency. Stay under 180 words.",
        dict(drafts=[r["answer"] for r in results], original_evidence=packet), 460)
    issues = re.findall(r"\[(?:your|insert|company|recipient|contact|name|customer|client|sender|signature)[^\]\n]{0,70}\]", summary, re.I)
    if calculation:
        from .columns import check_summary
        issues += check_summary(summary, calculation, request.brief + "\n" + request.context)
    if issues:
        record("Relay", "Review the draft checks before proceeding.", issues)
        return "blocked", {"calculation": calculation, "agents": results, "summary": summary, "missing": issues}
    record("Atlas", "Combined the team's work into one draft for review.")
    return "review", {"calculation": calculation, "agents": results, "summary": summary}
