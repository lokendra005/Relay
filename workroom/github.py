"""Read public organization evidence. No repository contents or credentials."""
import re

import httpx

ORG = r"[a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)*"


def handle(value: str):
    value = value.strip().lower()
    if len(value) > 39 or not re.fullmatch(ORG, value):
        raise ValueError("Enter GitHub organization handles, without URLs or @.")
    return value


def get(path: str, **params):
    r = httpx.get("https://api.github.com/" + path, params=params, timeout=15, trust_env=False,
                  headers={"User-Agent": "Relay-Sales-Research"})
    if r.status_code in (403, 429):
        raise ValueError("Public GitHub quota reached. Wait before retrying.")
    if r.status_code == 404:
        raise ValueError("GitHub could not find that organization.")
    return r.raise_for_status().json()


def organization(name: str):
    login = handle(name)
    data = get("orgs/" + login)
    if data["login"].lower() != login or data["type"] != "Organization":
        raise ValueError("The GitHub identity changed. Check the handle.")
    return dict(handle=login, name=data["name"] or data["login"],
                source="https://github.com/" + login, repos=data["public_repos"],
                description=(data["description"] or "")[:400])


def discover(topic: str, count: int = 3):
    if not re.fullmatch("[a-z0-9][a-z0-9-]{0,49}", topic) or not 1 <= count <= 5:
        raise ValueError("Use a GitHub topic such as developer-tools and a limit of 1–5.")
    result = get("search/repositories", q=f"topic:{topic} archived:false fork:false",
                 sort="stars", order="desc", per_page=40)
    matches = {}
    for item in result["items"]:
        if item["owner"]["type"] == "Organization":
            name = handle(item["owner"]["login"])
            matches.setdefault(name, item["full_name"])
            if len(matches) >= count:
                break
    if not matches:
        raise ValueError("No organizations found for that topic. Try a broader topic.")
    return matches
