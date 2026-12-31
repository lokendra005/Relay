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
