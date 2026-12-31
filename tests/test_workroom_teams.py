import pytest

from workroom.requests import General


def test_operator_controls_the_agent_budget():
    role = dict(role="Analyst", task="Review the defects")
    args = dict(channel="general", brief="Summarize a retrospective")
    for assignments in ([], [role]*5, [role | {"command": "run"}]):
        with pytest.raises(ValueError):
            General(**args, assignments=assignments)
    assert General(**args, assignments=[role]).assignments[0].role == "Analyst"


def test_plan_rejects_invalid_model_team(monkeypatch):
    from workroom import teams
    monkeypatch.setattr(teams, "generate", lambda *a, **kw: '{"assignments":[]}')
    with pytest.raises(ValueError):
        teams.plan(None, teams.Goal(brief="Analyze the incident"))


def test_handoff_excludes_unselected_memory():
    from workroom.teams import handoff
    req = General(channel="general", brief="Prepare a reply", context="The order is delayed.",
                  assignments=[dict(role="Support", task="Draft a response")], memory_ids=["x"])
    with pytest.raises(ValueError, match="knowledge"):
        handoff(req, [{"id": "y"}])
    assert handoff(req, [{"id": "y"}, {"id": "x"}])["decisions"] == [{"id": "x"}]


def test_parallel_delegation_and_monitoring(monkeypatch):
    import threading
    from workroom import teams
    gate = threading.Barrier(2, timeout=5)
    log = []

    def specialist(settings, a, packet):
        gate.wait()
        return "NEEDS INPUT: policy" if a.role == "Writer" else "Timeline"
    monkeypatch.setattr(teams, "specialize", specialist)
    team = [teams.Assignment(role=r, task="Review this") for r in ("Analyst", "Writer")]
    answers = teams.delegate(None, team, {}, lambda *a: log.append(a))
    assert [a["state"] for a in answers] == ["done", "waiting"]
    assert len(log) == 4
    assert all(a["elapsed_ms"] >= 0 for a in answers)


def test_missing_information_blocks_synthesis(monkeypatch):
    from workroom import teams
    req = General(channel="general", brief="Find the order date",
                  assignments=[dict(role="Support", task="Check the order")])
    monkeypatch.setattr(teams, "specialize", lambda *args: "NEEDS INPUT: order number")
    state, result = teams.run(None, req, [], lambda *args: None)
    assert state == "blocked" and "summary" not in result


def test_planner_receives_handoff_before_assigning(monkeypatch):
    from workroom import teams

    def generate(settings, instruction, evidence, *args, **kwargs):
        assert evidence["context"] == "Stock 56"
        return '{"assignments":[{"role":"Dispatch", "task":"Assess stock"}]}'
    monkeypatch.setattr(teams, "generate", generate)
    teams.plan(None, teams.Goal(brief="Review orders", context="Stock 56"))


def test_unfinished_customer_reply_requires_revision(monkeypatch):
    from workroom import teams
    req = General(channel="general", brief="Reply to Mia",
                  assignments=[dict(role="Support", task="Check the order")])
    monkeypatch.setattr(teams, "generate", lambda *args: "Hi Mia. Best, [Your Name]")
    state, result = teams.run(None, req, [], lambda *args: None)
    assert state == "blocked" and result["missing"] == ["[Your Name]"]


def test_specialist_context_not_distributed_to_other_workers(monkeypatch):
    from workroom import teams
    seen = {}

    def answer(settings, prompt, packet, *args):
        a = packet["assignment"]
        seen[a["role"]] = a["guidance"]
        return "done"
    monkeypatch.setattr(teams, "generate", answer)
    team = [teams.Assignment(role="Writer", task="Draft reply", guidance="Use plain English"),
            teams.Assignment(role="Editor", task="Check facts")]
    teams.delegate(None, team, {"supplied": "Hi", "decisions": []}, lambda *a: None)
    assert seen == {"Writer": "Use plain English", "Editor": ""}


def test_sequential_workers_receive_completed_output(monkeypatch):
    from workroom import teams
    seen = []

    def worker(settings, assignment, packet):
        seen.append(packet["previous"])
        return "draft" if not seen[-1] else "NEEDS INPUT: totals"
    monkeypatch.setattr(teams, "specialize", worker)
    req = General(channel="general", brief="Prepare a report", mode="sequential",
                  assignments=[dict(role=r, task="Write summary") for r in ("Author", "Reviewer", "Publisher")])
    state, out = teams.run(None, req, [], lambda *a: None)
    assert seen[1][0]["answer"] == "draft"
    assert state == "blocked" and len(out["agents"]) == 2


def test_worker_sees_verified_sum(monkeypatch):
    from workroom import teams
    data = []

    def answer(settings, prompt, packet, *args):
        data.append(packet["verified_calculation"]["sum"])
        return "Total 0.30"
    monkeypatch.setattr(teams, "generate", answer)
    req = General(channel="general", brief="Add the payments", total_column="paid", context="paid\n0.1\n0.20",
                  assignments=[dict(role="Accountant", task="Check the sum")])
    state, result = teams.run(None, req, [], lambda *a: None)
    assert data == ["0.30"]
    assert state == "review" and result["summary"] == "Total 0.30"
    assert result["calculation"]["sum"] == "0.30"


def test_warranty_draft_missing_recipient_is_flagged(monkeypatch):
    from workroom import teams
    req = General(channel="general", brief="Prepare warranty escalation",
                  assignments=[dict(role="Support", task="Check policy")])
    monkeypatch.setattr(teams, "generate", lambda *args: "Hello [Customer Name], case K-218.")
    state, result = teams.run(None, req, [], lambda *a: None)
    assert state == "blocked" and result["missing"] == ["[Customer Name]"]


def test_only_selected_decisions_reach_planning(monkeypatch):
    from workroom import teams
    monkeypatch.setattr("workroom.knuten.memories", lambda *a: [{"id": "first"}, {"id": "second", "title": "Terms", "summary": "30 days"}])

    def generate(settings, prompt, data, *a, **kw):
        assert data["policies"] == [{"title": "Terms", "summary": "30 days"}]
        return '{"assignments":[{"role":"Analyst", "task":"Review the agreement"}]}'
    monkeypatch.setattr(teams, "generate", generate)
    teams.plan(None, teams.Goal(brief="Review terms", memory_ids=["second"]))


def test_sequential_summary_preserves_the_last_specialists_correction(monkeypatch):
    from workroom import teams
    req = General(channel="general", brief="Allocate six units", mode="sequential",
                  assignments=[dict(role=r, task="Check stock") for r in ("Planner", "Allocator")])
    answers = iter(["Allocate nine units.", "B gets 3, C gets 2.\nOne unit remains."])
    monkeypatch.setattr(teams, "specialize", lambda *args: next(answers))
    state, out = teams.run(None, req, [], lambda *args: None)
    assert state == "review"
    assert out["summary"] == out["agents"][-1]["answer"] == "B gets 3, C gets 2.\nOne unit remains."
    assert out["agents"][0]["answer"] == "Allocate nine units."


def test_parallel_summary_preserves_each_answer_with_attribution(monkeypatch):
    from workroom import teams
    answers = {"Reliability": "From 1% to 6%, up 5 percentage points.\nCause unknown.",
               "Release": "Consider pausing the release."}
    req = General(channel="general", brief="Incident report", context="Cause unconfirmed.",
                  assignments=[dict(role=r, task="Check errors") for r in answers])
    monkeypatch.setattr(teams, "specialize", lambda _, assignment, packet: answers[assignment.role])
    state, out = teams.run(None, req, [], lambda *args: None)
    assert state == "review"
    assert out["summary"] == "Reliability\n" + answers["Reliability"] + "\n\nRelease\n" + answers["Release"]


def test_role_or_superseded_draft_cannot_supply_a_missing_csv_total(monkeypatch):
    from workroom import teams
    req = General(channel="general", brief="Add the costs", total_column="cost", context="cost\n10\n20",
                  assignments=[dict(role=r, task="Add costs") for r in ("Desk 30", "Review")])
    monkeypatch.setattr(teams, "specialize", lambda *args: "Costs are available.")
    state, out = teams.run(None, req, [], lambda *args: None)
    assert state == "blocked" and "omits" in out["missing"][0]
    answers = iter(["Total 30", "Costs are available."])
    monkeypatch.setattr(teams, "specialize", lambda *args: next(answers))
    req.mode = "sequential"
    state, out = teams.run(None, req, [], lambda *args: None)
    assert state == "blocked" and "omits" in out["missing"][0]


@pytest.mark.parametrize("mode", ["sequential", "parallel"])
def test_each_agent_must_state_the_verified_total_before_handoff(monkeypatch, mode):
    from workroom import teams
    req = General(channel="general", brief="Reconcile the invoices in INR", mode=mode,
                  total_column="net", context="net\n39250.50\n-1000.25",
                  assignments=[dict(role=r, task="Report the net total") for r in ("Analyst", "Reviewer")])
    called = []

    def answer(settings, assignment, packet):
        called.append(assignment.role)
        if assignment.role == "Analyst":
            return "The sum is INR 90,000.00. Old amount was 38,250.25."
        return "Total: INR 38,250.25."

    monkeypatch.setattr(teams, "specialize", answer)
    state, result = teams.run(None, req, [], lambda *args: None)
    assert state == "blocked"
    assert result["agents"][0]["state"] == "waiting"
    assert "Analyst" in result["missing"][0]
    assert len(called) == (1 if mode == "sequential" else 2)
