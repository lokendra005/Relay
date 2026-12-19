"""Read-only identity evidence. Crustdata Company Identify (live, opt-in) or labelled simulated evidence.

A lookup can flag a mismatch but can never change the internal register. One click per lookup,
5-second timeout, every failure mode is visible. The API key lives only in the environment.
"""
from __future__ import annotations

import os
import time
from typing import Any, Optional

try:
    import httpx
except ImportError:  # in-browser build: live lookups unavailable
    httpx = None

BASE = "https://api.crustdata.com"
API_VERSION = "2025-11-01"
TIMEOUT = 5.0


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "x-api-version": API_VERSION, "Content-Type": "application/json"}


def simulated(name: Optional[str], domain: Optional[str], company_id: Optional[str] = None) -> dict[str, Any]:
    """Labelled fictional evidence for the controlled demo. Not a real company lookup."""
    cands = [
        {"name": "Aster Tools Pvt Ltd (fictional)", "primary_domain": "aster-tools.example", "company_id": "SIM-1001",
         "confidence_score": 0.81, "matched_on": "name"},
        {"name": "Aster Services LLP (fictional)", "primary_domain": "aster-services.example", "company_id": "SIM-1002",
         "confidence_score": 0.78, "matched_on": "name"},
    ]
    q = (name or domain or "").lower()
    if company_id:
        cands = [c for c in cands if c["company_id"] == str(company_id)]
        for c in cands:
            c["matched_on"], c["confidence_score"] = "crustdata_company_id", 1.0
    elif domain:
        cands = [c for c in cands if c["primary_domain"] == domain.lower()] or cands
        for c in cands:
            c["matched_on"] = "domain"
    elif "service" in q:
        cands.sort(key=lambda c: "Services" not in c["name"])
    return {"source": "SIMULATED", "label": "Simulated evidence — fictional companies, no network call",
            "query": {"name": name, "domain": domain, "company_id": company_id}, "at": time.time(),
            "status": "OK" if cands else "EMPTY", "candidates": cands,
            "usage": {"credits": 0}}


def _parse(data: Any) -> list[dict[str, Any]]:
    items = data if isinstance(data, list) else [data]
    out = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("unexpected item")
        matched_on, match_type = item.get("matched_on"), item.get("match_type")
        for m in item.get("matches", []) or []:
            cd = m["company_data"]
            bi = cd.get("basic_info") or {}
            out.append({"name": bi.get("name"), "primary_domain": bi.get("primary_domain"),
                        "company_id": cd.get("crustdata_company_id"), "confidence_score": m.get("confidence_score"),
                        "matched_on": matched_on, "match_type": match_type})
    return out


_CACHE: dict[tuple[str, str], dict[str, Any]] = {}
LIVE_CAP = 2
_live_calls = {"n": 0}


def lookup(name: Optional[str] = None, domain: Optional[str] = None, *, live: bool = False,
           client: Optional[httpx.Client] = None, token: Optional[str] = None,
           company_id: Optional[str] = None) -> dict[str, Any]:
    """Session cache per normalized identifier + API version; live calls capped for the demo."""
    if not live:
        return simulated(name, domain, company_id)
    key = (("id:" + str(company_id).strip()) if company_id else
           ("domain:" + domain.strip().lower()) if domain else ("name:" + (name or "").strip().lower()), API_VERSION)
    if key in _CACHE:
        return _CACHE[key] | {"cached": True}
    if _live_calls["n"] >= LIVE_CAP:
        return {"source": "CRUSTDATA", "status": "UNAVAILABLE", "error": f"live lookup cap of {LIVE_CAP} reached",
                "candidates": [], "usage": {}, "query": {"name": name, "domain": domain}, "at": time.time()}
    res = identify(name, domain, live=True, client=client, token=token, company_id=company_id)
    if res["status"] not in ("NO_KEY",):
        _live_calls["n"] += 1
    if res["status"] in ("OK", "EMPTY"):
        _CACHE[key] = res
    return res


def identify(name: Optional[str] = None, domain: Optional[str] = None, *, live: bool = False,
             client: Optional[httpx.Client] = None, token: Optional[str] = None,
             company_id: Optional[str] = None) -> dict[str, Any]:
    if not live:
        return simulated(name, domain, company_id)
    token = token if token is not None else os.environ.get("CRUSTDATA_API_KEY")
    base = {"source": "CRUSTDATA", "label": "Live Crustdata Company Identify (public data)",
            "query": {"name": name, "domain": domain, "company_id": company_id}, "at": time.time(), "candidates": [],
            "usage": {}}
    if not token:
        return base | {"status": "NO_KEY", "error": "CRUSTDATA_API_KEY is not set on the server"}
    if httpx is None:
        return base | {"status": "UNAVAILABLE", "error": "live lookups need the local server"}
    if company_id:
        try:
            body: dict[str, Any] = {"crustdata_company_ids": [int(company_id)]}
        except ValueError:
            return base | {"status": "INVALID", "error": "a Crustdata company ID is a whole number"}
    else:
        body = {"domains": [domain]} if domain else {"names": [name]}
    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT)
    try:
        resp = client.post(f"{BASE}/company/identify", json=body, headers=_headers(token), timeout=TIMEOUT)
    except httpx.TimeoutException:
        return base | {"status": "TIMEOUT", "error": "no answer within 5 seconds"}
    except httpx.HTTPError as e:
        return base | {"status": "NETWORK_ERROR", "error": type(e).__name__}
    finally:
        if own:
            client.close()
    usage = {"credits": resp.headers.get("x-credits-used")}
    if resp.status_code in (401, 403):
        return base | {"status": "DENIED", "error": f"HTTP {resp.status_code}", "usage": usage}
    if resp.status_code == 429:
        return base | {"status": "RATE_LIMITED", "error": "HTTP 429", "usage": usage}
    if resp.status_code >= 400:
        return base | {"status": "HTTP_ERROR", "error": f"HTTP {resp.status_code}", "usage": usage}
    try:
        cands = _parse(resp.json())
    except Exception:
        return base | {"status": "MALFORMED", "error": "response did not match the documented shape", "usage": usage}
    if not cands:
        return base | {"status": "EMPTY", "usage": usage}
    return base | {"status": "OK", "candidates": cands, "usage": usage}


def compare(candidates: list[dict[str, Any]], register_value: dict[str, Any]) -> dict[str, Any]:
    """Advisory only: does the top public candidate agree with the stored register entry?"""
    if not candidates:
        return {"advisory": "NO_EVIDENCE", "opens_review": False}
    top = max(candidates, key=lambda c: c.get("confidence_score") or 0)
    agrees = (top.get("primary_domain") or "").lower() == (register_value.get("domain") or "").lower()
    return {"advisory": "AGREES" if agrees else "MISMATCH", "opens_review": not agrees, "top": top,
            "note": "Public evidence never changes the internal register and never auto-approves a score."}
