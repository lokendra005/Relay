"""Plan specialist roles locally. Only a user-submitted team can start work."""
import re
from time import monotonic

from pydantic import BaseModel, Field

from . import providers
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
    for key in ("guidance", "provider"):
        schema["properties"]["assignments"]["items"]["properties"].pop(key)
    raw = generate(settings, "Design a small team for the supplied goal. Return JSON with assignments: "
                   "two or three distinct specialist roles, with one concrete parallel task each. "
                   "Restrict tasks to the user goal and available context. No historical research or extra "
                   "requirements. Use short professional role names. They can reason over provided information, "
                   "analyze data and write outputs. They cannot call other services or take real-world "
                   "actions. Do not assign a manager or final editor. Write in the user's language.",
                   dict(goal=goal.brief, context=goal.context, policies=decisions), 420, schema=schema)
    proposed = Plan.model_validate_json(raw)
    # A model can ignore its schema. Only the operator can change provider or add guidance.
    return Plan(assignments=[Assignment(role=a.role, task=a.task) for a in proposed.assignments])


def handoff(request, memories):
    selected = {m["id"]: m for m in memories}
    if any(key not in selected for key in request.memory_ids):
        raise ValueError("Selected knowledge is unavailable. Refresh memory and review the brief.")
    decisions = [selected[k] for k in dict.fromkeys(request.memory_ids)]
    if request.remote:
        approved = {d.id: d.model_dump() for d in request.approved_decisions}
        if not request.remote_consent or any(approved.get(d["id"]) != d for d in decisions):
            raise ValueError("Selected decisions changed. Review the handoff and confirm sharing again.")
    return dict(goal=request.brief, supplied=request.context, decisions=decisions)


def specialize(settings, assignment, packet):
    missing = ("Use the provided facts to give a useful partial answer when possible. Mark unknowns "
               "explicitly. Ask for clarification only if nothing useful can be produced."
               if packet["supplied"].strip() or packet["decisions"] else
               "If the requested source information is absent, begin with NEEDS INPUT and say what is missing.")
    instruction = ("Complete only assignment.task for the stated goal in 140 words or fewer. "
                    "Use original evidence for facts. Previous drafts may be wrong. "
                    "Check constraints step by step, including eligibility, priority and available quantities. "
                    "Preserve exact numbers and verified totals. Do not add currency or placeholders. "
                    "State uncertainty and separate hypotheses and recommendations from facts. "
                    "Never invent results or claim to have taken an external action. " + missing)
    evidence = {"assignment": assignment.model_dump(), **packet}
    if assignment.provider == "local":
        return generate(settings, instruction, evidence, 360)
    return providers.ask(settings.provider_root, assignment.provider, instruction, evidence)


def delegate(settings, assignments, packet, record, start=1):
    from concurrent.futures import ThreadPoolExecutor, as_completed

    results = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        def worker(index, assignment):
            identity = {"agent": index, "provider": assignment.provider}
            record(assignment.role, assignment.task, {**identity, "state": "working"})
            began = monotonic()
            answer = specialize(settings, assignment, packet)
            state = "waiting" if answer.upper().startswith("NEEDS INPUT") else "done"
            item = {**identity, "role": assignment.role, "task": assignment.task,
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
    if request.remote:
        enabled = providers.available(settings.provider_root)
        if any(a.provider not in enabled for a in request.assignments):
            raise ValueError("A selected provider is unavailable for this workspace. Review the team.")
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
            previous = [{"answer": results[-1]["answer"]}] if results else []
            item, = delegate(settings, [assignment], packet | {"previous": previous}, record, start=index)
            results.append(item)
            if item["state"] == "waiting":
                break
    missing = [r["answer"] for r in results if r["state"] == "waiting"]
    if missing:
        record("Atlas", "Resolve the missing inputs before completing this task.")
        return "blocked", {"calculation": calculation, "agents": results, "missing": missing}
    # A second model pass can change figures or erase uncertainty. Keep each
    # parallel answer visible, and use the last specialist's answer for a chain.
    drafts = results[-1:] if request.mode == "sequential" else results
    summary = drafts[0]["answer"]
    if len(drafts) > 1:
        summary = "\n\n".join(f"{' '.join(r['role'].split())}\n{r['answer']}" for r in drafts)
    issues = re.findall(r"\[(?:your|insert|company|recipient|contact|name|customer|client|sender|signature)[^\]\n]{0,70}\]", summary, re.I)
    if calculation:
        from .columns import check_summary
        # A number in a role heading cannot stand in for a missing total.
        answers = "\n".join(r["answer"] for r in drafts)
        issues += check_summary(answers, calculation, request.brief + "\n" + request.context)
    if issues:
        record("Relay", "Review the draft checks before proceeding.", issues)
        return "blocked", {"calculation": calculation, "agents": results, "summary": summary, "missing": issues}
    record("Atlas", "Prepared the specialist work for review.")
    return "review", {"calculation": calculation, "agents": results, "summary": summary}
