from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from workroom import knuten, teams
from workroom.channels import STARTERS, TEAM_CHANNELS
from workroom.engine import inputs
from workroom.requests import General
from workroom.requirements import approval_issue
from workroom.routes import preflight


@pytest.mark.parametrize("starter", STARTERS, ids=[s["channel"] for s in STARTERS])
def test_starters_are_valid_independent_team_jobs(monkeypatch, starter):
    request = inputs.validate_python(starter["example"])
    assert request.channel == starter["channel"] and isinstance(request, General) and not request.remote
    memory = dict(id="selected", title="Local choice", summary="Required text: MEM-7")
    request.memory_ids = ["selected"]
    calls = []

    def read(settings, channel):
        calls.append(channel)
        return [memory]

    monkeypatch.setattr(knuten, "memories", read)
    monkeypatch.setattr("workroom.routes.Settings.load", lambda: None)
    monkeypatch.setattr(teams, "generate", lambda *a, **kw: '{"assignments":[{"role":"Lead","task":"Review this"}]}')
    teams.plan(None, teams.Goal(channel=request.channel, brief=request.brief, memory_ids=request.memory_ids))

    def answer(_, assignment, packet):
        assert "MEM-7" in packet["required_text"]
        assert set(request.must_include).issubset(packet["required_text"])
        value = " ".join(packet["required_text"])
        if request.total_column:
            value += ". Total " + packet["verified_calculation"]["sum"] + " INR"
        elif packet.get("sentence_count") == 2:
            value += ". Next step pending."
        return value

    monkeypatch.setattr(teams, "specialize", answer)
    state, outcome = teams.run(None, request, [memory], lambda *args: None)
    assert state == "review", outcome
    job = dict(channel=request.channel, brief=request.brief, inputs=request.model_dump(), outcome=outcome,
               steps=[dict(actor="Knuten", detail=[memory])])
    assert set(preflight(job)) == {"MEM-7", *request.must_include}
    assert calls == [request.channel] * 3
    monkeypatch.setattr(knuten, "memories", lambda *_: [])
    with pytest.raises(HTTPException, match="decisions changed"):
        preflight(job)


def test_new_channels_use_distinct_private_destinations_even_after_lost_reply(tmp_path, monkeypatch):
    from test_provision_workspace import FakeKnuten
    from workroom.settings import Settings
    import httpx

    s = Settings(workspace=uuid4(), general=uuid4(), sales=uuid4(), procurement=uuid4(), token="key", model_key="key")
    remote = FakeKnuten(monkeypatch, "support", lost=True)
    remote.rows["workspace"] = {"id":str(s.workspace)}
    with pytest.raises(httpx.ReadTimeout):
        knuten.channel_id(s, "support")
    channels = {k:knuten.channel_id(s,k) for k in TEAM_CHANNELS}
    assert len(set(channels.values())) == len(TEAM_CHANNELS)
    assert remote.posts.count("support") == 1
    remote.rows["support"]["visibility"] = "public"
    with pytest.raises(ValueError):
        knuten.channel_id(s, "support")


@pytest.mark.parametrize("values", [[""], ["a\nb"], ["x"*161], ["x"]*11])
def test_invalid_wording_cannot_enter_handoff(values):
    with pytest.raises(ValidationError):
        inputs.validate_python(STARTERS[0]["example"] | dict(must_include=values))


def test_missing_or_conflicting_wording_blocks_without_cross_channel_fallback(monkeypatch):
    request = General(**STARTERS[1]["example"])
    with pytest.raises(ValueError, match="conflicts"):
        teams.handoff(request.model_copy(update=dict(memory_ids=["x"])),
                      [dict(id="x", title="Private", summary="Forbidden text: K-218")])
    job = dict(channel=request.channel, brief=request.brief, inputs=request.model_dump(), steps=[],
               outcome=dict(summary="We have a request. A technician review is required."))
    with pytest.raises(HTTPException, match="K-218"):
        preflight(job)


@pytest.mark.parametrize("channel,facts,draft", [
    ("operations", "No partial shipment has been approved.", "Partial shipment is approved for 15:00."),
    ("people", "Access pending manager approval.", "Access has been granted."),
    ("people", "Access pending approval.", "Grant access promptly."),
    ("people", "Manager approval is pending.", "Access has been enabled."),
    ("operations", "Partial shipment pending approval.", "Ship the partial shipment now."),
])
def test_pending_authority_is_never_a_grant(channel, facts, draft, monkeypatch):
    assert approval_issue(channel, facts, draft)
    assert not approval_issue(channel, facts, facts)
    req = General(channel=channel, brief="Prepare the update", context=facts, mode="sequential",
                  assignments=[dict(role=r, task="Prepare the handoff") for r in ("Analyst", "Lead")])
    monkeypatch.setattr(teams, "specialize", lambda *args: draft)
    state, result = teams.run(None, req, [], lambda *args: None)
    assert state == "blocked" and len(result["agents"]) == 1 and "pending" in result["missing"][0]


def test_pending_approval_allows_safe_instructions_but_checks_the_rest():
    facts = "Approval is pending."
    for team, safe in (("people", "Do not grant access."), ("operations", "Never ship the partial order.")):
        assert not approval_issue(team, facts, safe)
        assert approval_issue(team, facts, safe + " It was approved.")
