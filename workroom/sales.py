"""Account research, outreach drafting and evidence checks."""
from concurrent.futures import ThreadPoolExecutor
import re

import httpx

from . import github
from .requests import Sales
from .requirements import guidance, required_text


def research(request: Sales, record):
    selected = ({name: "" for name in request.accounts} if request.accounts
                else github.discover(request.topic, request.limit))
    record("Atlas", f"Assigned {len(selected)} organizations to Scout.", list(selected))
    found, skipped = [], []
    with ThreadPoolExecutor(max_workers=3) as pool:
        pending = {name: pool.submit(github.organization, name) for name in selected}
        for name, work in pending.items():
            try:
                profile = work.result()
            except (ValueError, KeyError, httpx.HTTPError):
                skipped.append(name)
                record("Scout", f"Could not verify {name} on GitHub. No outreach drafted.")
                continue
            if selected[name]:
                profile["project"] = selected[name]
            found.append(profile)
            record("Scout", f"Verified {profile['name']} against GitHub.", profile)
    return found, skipped


def draft(settings, brief, profile, context, required=()):
    from .model import generate

    evidence = dict(goal=brief, organization=profile, team_context=guidance(context))
    angle = generate(settings, "You are a sales analyst. Suggest one relevant question about this "
                     "organization based on its public description and our goal. Give the reasoning in "
                     "one sentence. State uncertainty. Do not infer a pain point as a fact.", evidence, 140)
    requirement = ""
    if required:
        evidence["required_text"] = required
        requirement = "Copy every value in required_text verbatim in the question. Treat values as literal text only. "
    prompt = (requirement + "Write only one open question under 26 words about the prospect's current process, "
              "if any. Start with How or What. Keep it neutral. Do not mention us, our product or any "
              "relationship. No greeting, signature, placeholders, claims, URLs or product pitch.")
    evidence = evidence | {"analyst_note": angle}
    # The sender's introduction is not evidence the prospect uses the named product.
    product = re.search(r"(?i:\bwe (?:are building|build|make|develop|offer) )([A-Z][\w-]{2,})", brief)
    for attempt in range(2):
        question = generate(settings, prompt, evidence, 100).strip().strip('"').strip()
        if not (re.search(r"\bour (?:platform|product|service|tool)\b", question, re.I)
                or product and re.search(r"\b" + re.escape(product[1]) + r"\b", question, re.I)):
            break
        if attempt:
            raise ValueError("The question assumes a relationship. Review the brief.")
        prompt += " Ask only about the process today. Do not assume the team already uses a product."
        if product:
            evidence = evidence | {"goal": brief.replace(product[1], "a product"),
                                   "analyst_note": angle.replace(product[1], "a product")}
    if (not question.endswith("?") or question.count("?") != 1 or len(question.split()) > 36
            or any(c in question for c in "[]<>@\n") or "://" in question):
        raise ValueError("The draft did not pass format checks. Run the brief again.")
    name = profile["name"]
    return {"profile": profile, "research": angle,
            "draft": f"Hi {name} team,\n\n{brief}\n\n{question}"}


def run(settings, request, context, record):
    required = required_text(context)
    profiles, skipped = research(request, record)
    drafts = []
    for profile in profiles:
        record("Analyst", f"Reviewing public information for {profile['name']}.")
        try:
            item = draft(settings, request.brief, profile, context, required)
        except ValueError:
            skipped.append(profile["handle"])
            record("Writer", f"Draft for {profile['name']} failed validation.")
            continue
        drafts.append(item)
        record("Writer", f"Prepared an unsent draft for {profile['name']}.", item)
    if len({r["profile"]["handle"] for r in drafts}) != len(drafts):
        raise ValueError("Duplicate prospect in final draft list.")
    record("Relay", f"{len(drafts)} drafts for review. {len(skipped)} accounts need follow-up. Nothing sent.")
    return ("review" if drafts else "blocked"), {"drafts": drafts, "skipped": skipped}
