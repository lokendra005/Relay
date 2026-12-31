"""Account research, outreach drafting and evidence checks."""
from concurrent.futures import ThreadPoolExecutor

import httpx

from . import github
from .requests import Sales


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


def draft(settings, brief, profile, context):
    from .model import generate

    evidence = dict(goal=brief, organization=profile, team_context=context)
    angle = generate(settings, "You are a sales analyst. Suggest one relevant question about this "
                     "organization based on its public description and our goal. Give the reasoning in "
                     "one sentence. State uncertainty. Do not infer a pain point as a fact.", evidence, 140)
    question = generate(settings, "Write only one open question to the prospect, under 26 words. "
                        "Ask about their current process in relation to the goal. Start with How or What. "
                        "No greeting, signature, placeholders, claims, URLs or product pitch. "
                        "Do not assume they already use our product.",
                        evidence | {"analyst_note": angle}, 100)
    question = question.strip().strip('"').strip()
    if (not question.endswith("?") or question.count("?") != 1 or len(question.split()) > 36
            or any(c in question for c in "[]<>@\n") or "://" in question):
        raise ValueError("The draft did not pass format checks. Run the brief again.")
    name = profile["name"]
    return {"profile": profile, "research": angle,
            "draft": f"Hi {name} team,\n\n{brief}\n\n{question}"}


def run(settings, request, context, record):
    profiles, skipped = research(request, record)
    drafts = []
    for profile in profiles:
        record("Analyst", f"Reviewing public information for {profile['name']}.")
        try:
            item = draft(settings, request.brief, profile, context)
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
